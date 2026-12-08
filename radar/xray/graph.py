"""Read Python source without importing it or executing package setup."""

from __future__ import annotations

import ast
import re
import sys
import tomllib
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path

MAX_FILES = 2_000
MAX_FILE_BYTES = 400_000
MAX_BYTES = 30_000_000
SKIP_DIRS = {"__pycache__", "build", "dist", "node_modules"}
REPO_NAME = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+")
COMMIT = re.compile(r"[0-9a-f]{40}")
REQUIREMENT = re.compile(r"^\s*([A-Za-z0-9][A-Za-z0-9_.-]*)(.*)$")


@dataclass
class Source:
    path: str
    module: tuple[str, ...]
    package: tuple[str, ...]
    tree: ast.Module | None
    lines: int | None
    problem: str | None = None


def _read_sources(root: Path) -> tuple[list[Source], int, bool]:
    sources = []
    files_seen = 0
    bytes_read = 0
    truncated = False
    for folder, dirs, names in root.walk():
        dirs[:] = sorted(
            name for name in dirs
            if not name.startswith(".") and name not in SKIP_DIRS and not (folder / name).is_junction()
        )
        for name in sorted(names):
            path = folder / name
            if path.suffix != ".py" or path.is_symlink() or not path.is_file():
                continue
            files_seen += 1
            if files_seen > MAX_FILES:
                return sources, files_seen, True
            relative = path.relative_to(root)
            parts = relative.with_suffix("").parts
            if parts[0] == "src" and len(parts) > 1:
                parts = parts[1:]
            is_package = parts[-1] == "__init__"
            module = parts[:-1] if is_package else parts
            package = module if is_package else module[:-1]
            source = Source(relative.as_posix(), module, package, None, None)
            sources.append(source)
            remaining = MAX_BYTES - bytes_read
            try:
                with path.open("rb") as handle:
                    raw = handle.read(min(MAX_FILE_BYTES, remaining) + 1)
                bytes_read += len(raw)
                if len(raw) > MAX_FILE_BYTES or len(raw) > remaining:
                    source.problem = "source size limit"
                    truncated = True
                    if bytes_read > MAX_BYTES:
                        return sources, files_seen, truncated
                    continue
                source.lines = len(raw.splitlines())
                source.tree = ast.parse(raw, filename=source.path)
            except SyntaxError as exc:
                source.problem = f"syntax error at line {exc.lineno or 1}"
            except (OSError, ValueError, RecursionError, UnicodeError) as exc:
                source.problem = f"could not parse source ({type(exc).__name__})"
    return sources, files_seen, truncated


def _manifest(root: Path) -> tuple[dict, set[tuple[str, ...]]]:
    manifest = root / "pyproject.toml"
    if not manifest.is_file() or manifest.is_symlink():
        return {}, set()
    try:
        with manifest.open("rb") as handle:
            data = handle.read(MAX_FILE_BYTES + 1)
        if len(data) > MAX_FILE_BYTES:
            return {}, set()
        project = tomllib.loads(data.decode("utf-8")).get("project", {})
    except (OSError, UnicodeError, ValueError):
        return {}, set()
    if not isinstance(project, dict):
        return {}, set()
    dependencies = {}
    requirements = project.get("dependencies", [])
    for requirement in requirements if isinstance(requirements, list) else []:
        match = REQUIREMENT.fullmatch(requirement) if isinstance(requirement, str) else None
        if match:
            name, spec = match.groups()
            dependencies[name.lower().replace("-", "_")] = {
                "name": name, "declared_in": "pyproject.toml", "spec": spec.strip(), "group": "runtime"
            }
    scripts = project.get("scripts", {})
    entry_points = {
        tuple(target.split(":", 1)[0].split(".")) for target in scripts.values()
        if isinstance(target, str) and ":" in target
    } if isinstance(scripts, dict) else set()
    return dependencies, entry_points


def _definitions(tree: ast.Module | None) -> dict[str, dict]:
    definitions = {}
    for node in tree.body if tree else []:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            kind = "class" if isinstance(node, ast.ClassDef) else "function"
            definitions[node.name] = {"name": node.name, "type": kind, "line": node.lineno}
        elif isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            for target in targets:
                if isinstance(target, ast.Name):
                    definitions[target.id] = {"name": target.id, "type": "variable", "line": node.lineno}
    return definitions


def _module_index(sources: list[Source]) -> tuple[dict, set]:
    modules = defaultdict(list)
    namespaces = set()
    for source in sources:
        if source.module and all(part.isidentifier() for part in source.module):
            modules[source.module].append(source)
            namespaces.update(source.module[:size] for size in range(1, len(source.module)))
    return modules, namespaces


def _import_base(source: Source, node: ast.ImportFrom) -> tuple[str, ...] | None:
    module = tuple(node.module.split(".")) if node.module else ()
    if node.level == 0:
        return module
    if node.level > len(source.package):
        return None
    return source.package[:len(source.package) - node.level + 1] + module


def _bound_name(node: ast.Import | ast.ImportFrom, alias: ast.alias) -> str:
    if alias.asname:
        return alias.asname
    return alias.name.split(".", 1)[0] if isinstance(node, ast.Import) else alias.name


def _attribute_path(node: ast.AST) -> tuple[str, ...]:
    attributes = []
    while isinstance(node, ast.Attribute):
        attributes.append(node.attr)
        node = node.value
    if isinstance(node, ast.Name):
        return (node.id, *reversed(attributes))
    return ()


def _uses(nodes: list[ast.AST]) -> tuple[Counter, dict]:
    bindings = Counter()
    uses = defaultdict(set)
    for node in nodes:
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            bindings.update(_bound_name(node, alias) for alias in node.names)
        elif isinstance(node, ast.Name) and isinstance(node.ctx, (ast.Store, ast.Del)):
            bindings[node.id] += 1
        elif isinstance(node, ast.arg):
            bindings[node.arg] += 1
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            bindings[node.name] += 1
        elif isinstance(node, ast.ExceptHandler) and node.name:
            bindings[node.name] += 1
        elif isinstance(node, (ast.MatchAs, ast.MatchStar)) and node.name:
            bindings[node.name] += 1
        elif isinstance(node, ast.MatchMapping) and node.rest:
            bindings[node.rest] += 1
        if isinstance(node, (ast.Name, ast.Attribute)) and isinstance(node.ctx, ast.Load):
            path = _attribute_path(node)
            if path:
                uses[path].add(node.lineno)
    return bindings, uses


def _entry_point(source: Source, scripts: set) -> str | None:
    if source.module in scripts:
        return "console-script"
    if source.tree is None:
        return None
    if source.path.endswith("/__main__.py") or source.path == "__main__.py":
        return "module-main"
    for node in source.tree.body:
        if not isinstance(node, ast.If) or not isinstance(node.test, ast.Compare):
            continue
        left, ops, right = node.test.left, node.test.ops, node.test.comparators
        if (isinstance(left, ast.Name) and left.id == "__name__" and len(ops) == 1
                and isinstance(ops[0], ast.Eq) and isinstance(right[0], ast.Constant)
                and right[0].value == "__main__"):
            return "main-guard"
    return None


class ImportGraph:
    def __init__(self, sources: list[Source], dependencies: dict):
        self.modules, self.namespaces = _module_index(sources)
        self.dependencies = dependencies
        self.definitions = {source.path: _definitions(source.tree) for source in sources}
        self.edges: dict[tuple[str, str], dict] = {}
        self.external: dict[str, dict] = {}
        self.unresolved: list[dict] = []

    def target(self, module: tuple[str, ...]) -> tuple[Source | None, str | None]:
        """A path is usable only when every known parent is a package."""
        for size in range(1, len(module)):
            parents = self.modules.get(module[:size], [])
            if len(parents) > 1:
                return None, "ambiguous parent package"
            if parents and not parents[0].path.endswith("/__init__.py"):
                return None, "parent is a module, not a package"
        matches = self.modules.get(module, [])
        if len(matches) > 1:
            return None, "ambiguous local module"
        if not matches:
            return None, None
        target = matches[0]
        for size in range(1, len(module)):
            parents = self.modules.get(module[:size], [])
            if parents and not target.path.startswith(parents[0].path.removesuffix("__init__.py")):
                return None, "module is outside its package root"
        return target, None

    def missing(self, source: Source, line: int, name: str, reason: str) -> None:
        self.unresolved.append({"file": source.path, "line": line, "import": name, "why": reason})

    def record_external(self, source: Source, module: tuple[str, ...]) -> bool:
        name = module[0]
        root = (name,)
        if root in self.modules or root in self.namespaces:
            return False
        dependency = self.dependencies.get(name.lower())
        if dependency is None and name in sys.stdlib_module_names:
            dependency = {"name": name, "declared_in": None, "spec": None, "group": "stdlib"}
        if dependency is None:
            return False
        entry = self.external.setdefault(name, dependency | {"imported_by": set()})
        entry["imported_by"].add(source.path)
        return True

    def _edge(self, source: Source, target: Source, line: int, symbols: list[dict]) -> None:
        if source.path == target.path:
            return
        key = source.path, target.path
        edge = self.edges.setdefault(key, {
            "from": source.path, "to": target.path, "kind": "import", "lines": set(), "symbols": {},
        })
        edge["lines"].add(line)
        for symbol in symbols:
            key = symbol["name"], symbol["type"]
            entry = edge["symbols"].setdefault(key, symbol | {"used_at": set()})
            entry["used_at"].update(symbol["used_at"])

    def _module_symbols(self, target: Source, name: str, prefix: tuple, line: int, uses: dict) -> list:
        lines = lambda positions: sorted(position for position in positions if position >= line)
        items = [{"name": name, "type": "module", "used_at": lines(uses.get(prefix, []))}]
        for symbol, definition in self.definitions[target.path].items():
            used_at = lines(uses.get((*prefix, symbol), []))
            if used_at:
                items.append({"name": symbol, "type": definition["type"], "used_at": used_at})
        return items

    def _export_kind(self, target: Source, name: str) -> str | None:
        known = self.definitions[target.path].get(name)
        if known:
            return known["type"]
        if target.tree is None:
            return None
        # A top-level explicit import binds an attribute on the module. Its own
        # import edge carries the origin, without inventing a direct link to it.
        for node in target.tree.body:
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                if any(alias.name != "*" and _bound_name(node, alias) == name for alias in node.names):
                    return "re-export" if target.path.endswith("/__init__.py") else "imported"
        return None

    def inspect(self, source: Source) -> None:
        if source.tree is None:
            return
        nodes = list(ast.walk(source.tree))
        bindings, uses = _uses(nodes)
        top_level = set(source.tree.body)
        for node in nodes:
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                for alias in node.names:
                    bound = _bound_name(node, alias)
                    proven_uses = uses if node in top_level and bindings[bound] == 1 else {}
                    self._inspect_alias(source, node, alias, proven_uses)
            elif isinstance(node, ast.Call) and _attribute_path(node.func) in {
                ("__import__",), ("importlib", "import_module"),
            }:
                self.missing(source, node.lineno, ".".join(_attribute_path(node.func)), "dynamic import")

    def _inspect_alias(self, source: Source, node: ast.Import | ast.ImportFrom, alias: ast.alias,
                       uses: dict) -> None:
        relative = isinstance(node, ast.ImportFrom) and node.level > 0
        if isinstance(node, ast.Import):
            module = tuple(alias.name.split("."))
            spelling = alias.name
        else:
            module = _import_base(source, node)
            spelling = f"{'.' * node.level}{node.module or ''} import {alias.name}"
            if module is None:
                self.missing(source, node.lineno, spelling, "relative import leaves package")
                return
        target, reason = self.target(module)
        if reason:
            self.missing(source, node.lineno, spelling, reason)
            return
        if isinstance(node, ast.ImportFrom):
            if self._inspect_from(source, node, alias, module, target, uses):
                return
        elif target:
            prefix = (alias.asname,) if alias.asname else module
            self._edge(source, target, node.lineno,
                       self._module_symbols(target, alias.name, prefix, node.lineno, uses))
            return
        if module in self.namespaces and isinstance(node, ast.Import):
            self.missing(source, node.lineno, spelling, "namespace package has no source file")
            return
        if not relative and module and self.record_external(source, module):
            return
        self.missing(source, node.lineno, spelling, "no unambiguous source in this checkout")

    def _inspect_from(self, source: Source, node: ast.ImportFrom, alias: ast.alias, module: tuple,
                      target: Source | None, uses: dict) -> bool:
        kind = self._export_kind(target, alias.name) if target else None
        bound = _bound_name(node, alias)
        package = module in self.namespaces or (target and target.path.endswith("/__init__.py"))
        if package and kind is None and alias.name != "*":
            submodule, reason = self.target((*module, alias.name))
            if reason:
                self.missing(source, node.lineno, f"{'.'.join(module)} import {alias.name}", reason)
                return True
            if submodule:
                self._edge(source, submodule, node.lineno,
                           self._module_symbols(submodule, alias.name, (bound,), node.lineno, uses))
                return True
        if not target:
            return False
        if kind is None:
            reason = "wildcard import" if alias.name == "*" else "symbol has no static definition"
            self.missing(source, node.lineno, f"{'.'.join(module)} import {alias.name}", reason)
        used_at = sorted(line for line in uses.get((bound,), ()) if line >= node.lineno) if kind else []
        self._edge(source, target, node.lineno,
                   [{"name": alias.name, "type": kind or "unknown", "used_at": used_at}])
        return True

    def export_edges(self) -> list[dict]:
        return [
            edge | {"lines": sorted(edge["lines"]), "symbols": [
                symbol | {"used_at": sorted(symbol["used_at"])}
                for _, symbol in sorted(edge["symbols"].items())
            ]}
            for _, edge in sorted(self.edges.items())
        ]


def build_graph(repo: str, commit: str, source: Path) -> dict:
    """Return source facts for a caller-verified local checkout at a pinned commit."""
    if not REPO_NAME.fullmatch(repo) or any(part in {".", ".."} for part in repo.split("/")):
        raise ValueError("repo must be a GitHub owner/repository name")
    if not COMMIT.fullmatch(commit):
        raise ValueError("commit must be a full lowercase Git SHA")
    if not source.is_dir() or source.is_symlink() or source.is_junction():
        raise ValueError("source must be an existing local directory")
    sources, files_seen, truncated = _read_sources(source)
    dependencies, scripts = _manifest(source)
    graph = ImportGraph(sources, dependencies)
    files = []
    for file in sorted(sources, key=lambda row: row.path):
        graph.inspect(file)
        files.append({
            "path": file.path, "lines": file.lines, "kind": "source" if file.tree else "unparsed",
            "defines": sorted(graph.definitions[file.path].values(), key=lambda row: row["line"]),
            "entry_point": _entry_point(file, scripts),
        })
        if file.problem:
            files[-1]["problem"] = file.problem
    parsed = sum(file.tree is not None for file in sources)
    return {
        "repo": repo, "commit": commit, "languages": {"Python": parsed}, "files": files,
        "edges": graph.export_edges(), "external": [
            external | {"imported_by": sorted(external["imported_by"])}
            for _, external in sorted(graph.external.items())
        ],
        "unresolved": sorted(graph.unresolved, key=lambda row: (row["file"], row["line"], row["import"])),
        "limits": {"files_seen": files_seen, "files_parsed": parsed, "truncated": truncated},
    }
