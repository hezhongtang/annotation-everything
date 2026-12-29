"""供只读试行和修复用例建立独立合成仓库。"""

import os
import subprocess
from unittest.mock import patch


def init_synthetic_git(test, root):
    """被测命令也只继承合成仓库的 Git 配置，不使用用户钩子、模板或签名。"""
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull, GIT_TERMINAL_PROMPT="0")
    clean = patch.dict(os.environ, env, clear=True)
    clean.start()
    test.addCleanup(clean.stop)

    def git(*args):
        return subprocess.check_output(["git", *args], cwd=root, env=env, stderr=subprocess.PIPE)

    git("init", "-q", "--template=")
    for key, value in (
        ("user.name", "Synthetic"),
        ("user.email", "test@example.invalid"),
        ("maintenance.auto", "false"),
        ("core.hooksPath", os.devnull),
    ):
        git("config", key, value)
    return git
