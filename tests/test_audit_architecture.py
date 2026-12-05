"""Regression coverage for truthful dependency analysis and CLI wiring."""
import ast
from pathlib import Path

from autoharness import cli, codemap


def test_dependency_graph_includes_lazy_and_conditional_imports(tmp_path):
    pkg = tmp_path / "pkg"
    pkg.mkdir()
    (pkg / "__init__.py").write_text("")
    (pkg / "a.py").write_text("def load():\n    from . import b as other\n")
    (pkg / "b.py").write_text("if True:\n    from pkg import a\n")
    data = codemap.generate_codemap(tmp_path)
    graph = codemap.build_dependency_graph(data)
    assert graph["adjacency"]["pkg/a.py"] == ["pkg/b.py"]
    assert graph["adjacency"]["pkg/b.py"] == ["pkg/__init__.py", "pkg/a.py"]
    assert codemap.detect_architecture_cycles(graph)
    # Compact display keeps module-level imports, dependency metadata includes lazy imports.
    assert data["modules"]["pkg/a.py"]["imports"] == []


def test_dependency_graph_resolves_package_when_scanning_package_root_directly(tmp_path):
    pkg = tmp_path / "pkg"
    pkg.mkdir()
    (pkg / "__init__.py").write_text("")
    (pkg / "a.py").write_text("from pkg import b\n")
    (pkg / "b.py").write_text("def helper():\n    from pkg import a\n")
    graph = codemap.build_dependency_graph(codemap.generate_codemap(pkg))
    assert graph["adjacency"]["a.py"] == ["__init__.py", "b.py"]
    assert graph["adjacency"]["b.py"] == ["__init__.py", "a.py"]
    assert codemap.detect_architecture_cycles(graph)


def test_relative_dotted_import_resolves_submodule(tmp_path):
    pkg = tmp_path / "pkg"
    (pkg / "sub").mkdir(parents=True)
    (pkg / "a.py").write_text("from .sub import worker\n")
    (pkg / "sub" / "__init__.py").write_text("")
    (pkg / "sub" / "worker.py").write_text("")
    graph = codemap.build_dependency_graph(codemap.generate_codemap(tmp_path))
    assert graph["adjacency"]["pkg/a.py"] == ["pkg/sub/__init__.py", "pkg/sub/worker.py"]


def test_external_import_does_not_match_unrelated_stem(tmp_path):
    (tmp_path / "local").mkdir()
    (tmp_path / "local" / "worker.py").write_text("")
    (tmp_path / "a.py").write_text("from vendor.worker import Thing\n")
    graph = codemap.build_dependency_graph(codemap.generate_codemap(tmp_path))
    assert graph["adjacency"]["a.py"] == []
    assert graph["external_imports"]["a.py"] == ["vendor"]


def test_cli_uses_explicit_imports_and_has_skim_execution_options():
    tree = ast.parse(Path(cli.__file__).read_text(encoding="utf-8"))
    assert not any(isinstance(n, ast.ImportFrom) and any(a.name == "*" for a in n.names) for n in ast.walk(tree))
    args = cli.build_parser().parse_args(["skim", "python -V", "--cmd", "--timeout", "2"])
    assert args.cmd == "skim"
    assert args.execute_command is True
    assert args.timeout == 2
