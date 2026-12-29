// Developer-only, reads one in-memory batch. Never load source modules or discover project config.
"use strict";
const fs = require("node:fs");
const path = require("node:path").posix;
const {isBuiltin} = require("node:module");
const {parse} = require("@babel/parser");
const traverse = require("@babel/traverse").default;
const css = require("css-tree");
const globals = require("globals");

const {fragments, names, packages} = JSON.parse(fs.readFileSync(0, "utf8"));
const paths = new Set(names);
const results = [];
const panes = "skill/annotation-everything/word-taskpane/";
const bindings = new Map();
const programs = [];

function stylesheet(file, text, report) {
  const tree = css.parse(text, {
    positions: true,
    onParseError(error) { report("css.syntax", error.line); }
  });
  // css-tree recovers an unclosed block at EOF. Confirm closing tokens outside comments and strings.
  const stack = [];
  css.tokenize(text, (_type, start, end) => {
    const tok = text.slice(start, end);
    if (tok === "{") stack.push(start);
    if (tok === "}" && stack.pop() === undefined) report("css.syntax", text.slice(0, start).split("\n").length);
  });
  for (const pos of stack) report("css.syntax", text.slice(0, pos).split("\n").length);
  css.walk(tree, {
    visit: "Url",
    enter(url) {
      const target = url.value.split(/[?#]/)[0];
      if (!target || /^([a-z][a-z0-9+.-]*:|\/\/)/i.test(target)) return;
      const local = target.startsWith("/") ? target.slice(1) : path.join(path.dirname(file), target);
      if (!paths.has(local)) report("css.reference", url.loc.start.line);
    }
  });
  css.walk(tree, {
    visit: "Block",
    enter(block) {
      const seen = new Set();
      block.children.forEach(decl => {
        if (decl.type !== "Declaration") return;
        const key = decl.property.toLowerCase();
        const line = decl.loc.start.line;
        if (key.startsWith("-")) return;
        const value = css.generate(decl.value);
        const signature = key + ":" + value + ":" + decl.important;
        if (seen.has(signature)) report("css.duplicate", line);
        seen.add(signature);
        if (!css.lexer.getProperty(key)) report("css.property", line);
        else if (!/\b(var|env)\(|^-[a-z]+-/i.test(value) && !css.lexer.matchProperty(key, decl.value).matched)
          report("css.value", line);
      });
    }
  });
}

function hasModule(file, name, node) {
  if (name.startsWith(".")) {
    const target = path.join(path.dirname(file), name);
    return ["", ".js", ".cjs", ".tsx", ".json", "/index.js", "/index.tsx"].some(ext => paths.has(target + ext));
  }
  if (isBuiltin(name)) return node;
  const packageName = name.split("/").slice(0, name.startsWith("@") ? 2 : 1).join("/");
  let dir = path.dirname(file);
  for (;;) {
    const manifest = path.join(dir, "package.json");
    if (Object.hasOwn(packages, manifest)) return packages[manifest].includes(packageName);
    if (dir === ".") return false;
    dir = path.dirname(dir);
  }
}

for (const [index, [file, kind, , text]] of fragments.entries()) {
  const report = (rule, line) => results.push([index, rule, line]);
  if (kind === "css") {
    stylesheet(file, text, report);
    continue;
  }
  const pane = file.startsWith(panes);
  const node = ["commonjs", "node", "test"].includes(kind);
  const tsx = kind === "tsx";
  const category = tsx ? "tsx." : "js.";
  const script = kind === "browser";
  const group = pane ? panes : script ? file : index;
  if (!bindings.has(group)) bindings.set(group, new Set());
  const shared = bindings.get(group);
  let ast;
  try {
    ast = parse(text, {
      sourceType: script ? "script" : node && kind !== "node" ? "commonjs" : "module",
      plugins: tsx ? ["jsx", "typescript"] : []
    });
  } catch (error) {
    if (!error.loc) throw error;
    report(category + "syntax", error.loc.line);
    continue;
  }
  // Babel can keep a type declaration as the sole global for a name also used at runtime.
  const runtimeGlobals = Object.create(null);
  const enumScopes = new Map();
  const referencedTypes = new Set();
  function typeImport(binding) {
    return binding && (binding.path.node.importKind === "type" || binding.path.parent.importKind === "type");
  }
  traverse(ast, {
    Program(p) {
      for (const [key, binding] of Object.entries(p.scope.bindings)) {
        if (!tsx || !typeImport(binding)) shared.add(key);
      }
      if (!tsx) p.stop();
    },
    TSEnumDeclaration(p) {
      if (!enumScopes.has(p.scope)) enumScopes.set(p.scope, new Set());
      enumScopes.get(p.scope).add(p.node.id.name);
    },
    "Identifier|JSXIdentifier"(p) {
      const {name} = p.node;
      const binding = p.scope.getBinding(name);
      if (binding && typeImport(binding) && p.isReferencedIdentifier()) referencedTypes.add(binding);
      else if (binding || !p.scope.hasGlobal(name)) return;
      if (!p.isReferencedIdentifier() && !p.isBindingIdentifier()) return;
      if (p.findParent(q => q.isTSType() || q.isTSInterfaceDeclaration() || q.isTSTypeAliasDeclaration())) return;
      const owner = p.findParent(q => q.isTSEnumDeclaration());
      if (owner && owner.node.members.some(m => m.id.name === name)) return;
      (runtimeGlobals[name] ??= []).push(p);
    }
  });
  programs.push(() => {
    const allowed = {...globals.builtin, ...(kind === "node" ? globals.nodeBuiltin : node ? globals.node : globals.browser)};
    if (pane) Object.assign(allowed, {Office: true, Word: true});
    if (file === panes + "word-evidence.js") allowed.module = true;
    if (tsx) allowed.React = true;
    function checkImport(spec) {
      if (spec && spec.type === "StringLiteral" && !hasModule(file, spec.value, node))
        report(category + "import", spec.loc.start.line);
    }
    traverse(ast, {
      ImportDeclaration(p) { checkImport(p.node.source); },
      ExportNamedDeclaration(p) { checkImport(p.node.source); },
      ExportAllDeclaration(p) { checkImport(p.node.source); },
      CallExpression(p) {
        const fn = p.node.callee;
        if (fn.type === "Import" || (fn.name === "require" && !p.scope.getBinding("require")))
          checkImport(p.node.arguments[0]);
      },
      Program(p) {
        for (const [name, refs] of Object.entries(tsx ? runtimeGlobals : p.scope.globals)) {
          if (Object.hasOwn(allowed, name) || shared.has(name)) continue;
          // Enums are runtime values, including in nested scopes. Babel omits them from bindings.
          const ref = tsx ? refs.find(r => {
            for (let scope = r.scope; scope; scope = scope.parent) {
              if (enumScopes.get(scope)?.has(name)) return false;
            }
            return true;
          })?.node : refs;
          if (ref) report(category + "undefined", ref.loc.start.line);
        }
      },
      Scope(p) {
        for (const binding of Object.values(p.scope.bindings)) {
          if (!binding.referenced && !referencedTypes.has(binding) && binding.kind !== "param" && !binding.path.isCatchClause() && !binding.path.isFunctionExpression() && !binding.identifier.name.startsWith("_") &&
              !(p.isProgram() && pane)) report(category + "unused", binding.identifier.loc.start.line);
        }
      }
    });
  });
}
for (const check of programs) check();
process.stdout.write(JSON.stringify({count: fragments.length, results, node: process.version}));
