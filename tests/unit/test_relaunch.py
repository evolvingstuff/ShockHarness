"""PROCESS002: the program started again from sys.executable and its own sys.argv[0]."""

from collections.abc import Callable

from shockharness.analysis import CACHE_BYPASSED, AnalysisOptions, FileResult, analyze_text
from shockharness.config import EffectiveConfig

OPTIONS = AnalysisOptions(inline_suppressions=True, cache=CACHE_BYPASSED)
RULE = "PROCESS002"


def run(config: EffectiveConfig, path: str, text: str) -> FileResult:
    language = "python" if path.endswith(".py") else "javascript"
    return analyze_text(path, language, text, config, OPTIONS)


def lines(result: FileResult) -> list[int]:
    return [f.span.line for f in result.findings if f.rule_id == RULE]


def test_direct_and_through_a_local(strict_config: EffectiveConfig) -> None:
    text = (
        "import os\nimport subprocess\nimport sys\n\n\n"
        "def restart():\n"
        "    os.execv(sys.executable, [sys.executable, *sys.argv])\n"  # 7
        "\n\n"
        "def restart_with(extra, environ):\n"
        "    argv = [sys.executable, *sys.argv, *extra]\n"
        "    os.execve(sys.executable, argv, environ)\n"  # 12: through the local
        "\n\n"
        "def reload_child():\n"
        "    args = [sys.executable]\n"
        "    args += sys.argv\n"
        "    return subprocess.Popen(args)\n"  # 18: built with +=
        "\n\n"
        "def first_only():\n"
        "    subprocess.check_call([sys.executable, sys.argv[0], 'serve'])\n"  # 22
        "\n\n"
        "def appended():\n"
        "    command = [sys.executable]\n"
        "    command.extend(list(sys.argv))\n"
        "    os.spawnv(os.P_NOWAIT, sys.executable, command)\n"  # 28: extend, list() copy
    )
    assert lines(run(strict_config, "src/a.py", text)) == [7, 12, 18, 22, 28]


def test_one_binding_with_m_does_not_clear_the_others(strict_config: EffectiveConfig) -> None:
    text = (
        "import os\nimport subprocess\nimport sys\n\n\n"
        "def reload(spec):\n"
        "    argv = sys.argv\n"
        "    if spec is not None:\n"
        "        argv = ['-m', spec.name] + argv[1:]\n"
        "    if os.name == 'nt':\n"
        "        subprocess.Popen([sys.executable] + argv)\n"  # 11
        "    else:\n"
        "        os.execv(sys.executable, [sys.executable] + argv)\n"  # 13
    )
    assert lines(run(strict_config, "src/a.py", text)) == [11, 13]


def test_safe_forms_are_quiet(strict_config: EffectiveConfig) -> None:
    text = (
        "import os\nimport subprocess\nimport sys\nfrom pathlib import Path\n\n\n"
        "def as_module():\n"
        "    os.execv(sys.executable, [sys.executable, '-m', 'app', *sys.argv[1:]])\n"
        "\n\n"
        "def arguments_only():\n"
        "    subprocess.run([sys.executable, 'worker.py', *sys.argv[1:]], check=True)\n"
        "\n\n"
        "def own_file():\n"
        "    os.execv(sys.executable, [sys.executable, __file__, *sys.argv[1:]])\n"
        "\n\n"
        "def checked():\n"
        "    entry = Path(sys.argv[0])\n"
        "    if not entry.is_file():\n"
        "        raise RuntimeError('cannot restart')\n"
        "    os.execv(sys.executable, [sys.executable, *sys.argv])\n"
        "\n\n"
        "def helper_built(build):\n"
        "    command = build(sys.executable, sys.argv)\n"
        "    os.execv(command[0], command)\n"
        "\n\n"
        "def not_a_process(app):\n"
        "    app.run([sys.executable, *sys.argv])\n"
        "\n\n"
        "def only_the_program():\n"
        "    os.execv(sys.argv[0], sys.argv)\n"
    )
    assert lines(run(strict_config, "src/a.py", text)) == []


def test_imports_resolve_and_nested_scopes_are_their_own(strict_config: EffectiveConfig) -> None:
    text = (
        "import sys\nfrom os import execv\nimport subprocess as sp\n\n\n"
        "def outer():\n"
        "    argv = [sys.executable, *sys.argv]\n"
        "    def inner(argv=None):\n"
        "        sp.call(argv)\n"  # the inner argv is its own parameter
        "    execv(sys.executable, argv)\n"  # 10
        "    return inner\n"
    )
    assert lines(run(strict_config, "src/a.py", text)) == [10]


def test_catalog_scopes_the_rule(make_config: Callable[[str], EffectiveConfig]) -> None:
    text = (
        "import os\nimport sys\n\n\n"
        "def f():\n    os.execv(sys.executable, [sys.executable] + sys.argv)\n"
    )
    assert lines(run(make_config(""), "src/a.py", text)) == [6]
    narrowed = make_config(
        '[tool.shockharness.rules.processes]\npython_relaunch_apis = ["os.execve"]\n'
    )
    assert lines(run(narrowed, "src/a.py", text)) == []
    assert lines(run(make_config(""), "tests/test_a.py", text)) == []  # production files only


def test_not_reported_outside_python(strict_config: EffectiveConfig) -> None:
    text = (
        "const { execFileSync } = require('child_process');\n"
        "execFileSync(process.execPath, process.argv);\n"
    )
    assert lines(run(strict_config, "src/a.js", text)) == []
