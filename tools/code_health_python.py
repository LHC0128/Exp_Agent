"""Python 源码解析：顶层定义、函数跨度、动态属性名与未使用判定。"""

from __future__ import annotations

import ast
from typing import cast
from dataclasses import dataclass
from collections import Counter, defaultdict
import re
from .code_health_scan import SourceFile, _area

_IDENTIFIER = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


# 动态属性访问：getattr(module, "step_" + item) 这类拼接名不会以完整名称出现在源码里，
# 需要用固定前缀/后缀把可能被动态调用的定义排除在“未使用”之外，避免误报。
_DYNAMIC_ATTR_CALLS = frozenset({"getattr", "setattr", "delattr", "hasattr"})


_DYNAMIC_MARKERS = tuple(name + "(" for name in _DYNAMIC_ATTR_CALLS)


@dataclass(frozen=True)
class Definition:
    """待判定是否使用的模块级定义。"""

    rel: str
    line: int
    name: str
    kind: str  # function 或 class
    decorated: bool
    area: str
    lines: int


@dataclass(frozen=True)
class FunctionSpan:
    """一个函数/方法的行数区间。"""

    rel: str
    line: int
    name: str
    kind: str  # function、method 或 nested
    lines: int
    category: str
    area: str


@dataclass(frozen=True)
class ParsedPython:
    """Python 源码的解析结果。"""

    definition_tokens: dict[str, Counter]
    definitions: list[Definition]
    functions: list[FunctionSpan]
    dynamic_prefixes: dict[str, set[str]]
    dynamic_suffixes: dict[str, set[str]]
    warnings: list[str]


@dataclass(frozen=True)
class ScanResult:
    """一次扫描的原始结果。"""

    files: list[SourceFile]
    references: list[tuple[str, str]]
    definitions: list[Definition]
    functions: list[FunctionSpan]
    definition_tokens: dict[str, Counter]
    dynamic_prefixes: dict[str, set[str]]
    dynamic_suffixes: dict[str, set[str]]
    warnings: list[str]


DefinitionNode = ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef


def _iter_definition_nodes(tree: ast.Module) -> list[tuple[DefinitionNode, str]]:
    """按语句层级遍历函数/类定义，不进入表达式子树。"""
    found: list[tuple[DefinitionNode, str]] = []

    def visit_statements(statements: list[ast.stmt], context: str) -> None:
        for node in statements:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                found.append((node, "nested" if context == "function" else
                              "method" if context == "class" else "function"))
                visit_statements(node.body, "function")
            elif isinstance(node, ast.ClassDef):
                found.append((node, "class" if context == "module" else "nested_class"))
                visit_statements(node.body, "class")
            elif isinstance(node, (ast.If, ast.For, ast.AsyncFor, ast.While)):
                visit_statements(node.body, context)
                visit_statements(node.orelse, context)
            elif isinstance(node, (ast.With, ast.AsyncWith)):
                visit_statements(node.body, context)
            elif isinstance(node, ast.Try) or type(node).__name__ == "TryStar":
                # TryStar（3.11+）与 Try 字段相同。
                try_node = cast(ast.Try, node)
                visit_statements(try_node.body, context)
                for handler in try_node.handlers:
                    visit_statements(handler.body, context)
                visit_statements(try_node.orelse, context)
                visit_statements(try_node.finalbody, context)
            elif isinstance(node, ast.Match):
                for case in node.cases:
                    visit_statements(case.body, context)

    visit_statements(tree.body, "module")
    return found


def _leftmost_literal(node: ast.AST) -> str | None:
    while isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        node = node.left
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return None


def _rightmost_literal(node: ast.AST) -> str | None:
    while isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        node = node.right
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return None


def _dynamic_name_edges(node: ast.AST) -> tuple[str | None, str | None]:
    """从动态属性名表达式提取可能的固定前缀与后缀。"""
    if isinstance(node, ast.JoinedStr):
        if not any(isinstance(value, ast.FormattedValue) for value in node.values):
            return None, None
        first, last = node.values[0], node.values[-1]
        prefix = first.value if isinstance(first, ast.Constant) else None
        suffix = last.value if isinstance(last, ast.Constant) else None
        return (prefix if isinstance(prefix, str) else None,
                suffix if isinstance(suffix, str) else None)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        return _leftmost_literal(node), _rightmost_literal(node)
    return None, None


def _module_bindings(tree: ast.Module) -> dict[str, str]:
    """收集当前文件里的模块导入别名，返回 绑定名 -> 模块名末段。"""
    bindings: dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.asname:
                    bindings[alias.asname] = alias.name.split(".")[-1]
                else:
                    bindings[alias.name.split(".")[0]] = alias.name.split(".")[0]
        elif isinstance(node, ast.ImportFrom):
            for alias in node.names:
                if alias.name != "*":
                    bindings[alias.asname or alias.name] = alias.name
    return bindings


def _dynamic_attr_edges(tree: ast.Module) -> tuple[dict[str, set[str]], dict[str, set[str]]]:
    """收集按模块动态取属性时拼接名的固定前缀/后缀，键为模块名末段。

    只解析目标为模块别名的 getattr 调用；目标是实例（self、仪器对象等）时，
    拼接出的属性名不会指向模块级函数，不纳入判定。
    """
    prefixes: dict[str, set[str]] = defaultdict(set)
    suffixes: dict[str, set[str]] = defaultdict(set)
    bindings = _module_bindings(tree)
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call) or len(node.args) < 2:
            continue
        func = node.func
        if not isinstance(func, ast.Name) or func.id not in _DYNAMIC_ATTR_CALLS:
            continue
        target = node.args[0]
        if not isinstance(target, ast.Name) or target.id not in bindings:
            continue
        module_name = bindings[target.id]
        prefix, suffix = _dynamic_name_edges(node.args[1])
        if prefix:
            prefixes[module_name].add(prefix)
        if suffix:
            suffixes[module_name].add(suffix)
    return dict(prefixes), dict(suffixes)


def parse_python_files(files: list[SourceFile]) -> ParsedPython:
    """解析 Python 源码，返回定义名次数、模块级定义、函数跨度与警告。"""
    definition_tokens: dict[str, Counter] = defaultdict(Counter)
    definitions: list[Definition] = []
    functions: list[FunctionSpan] = []
    dynamic_prefixes: dict[str, set[str]] = defaultdict(set)
    dynamic_suffixes: dict[str, set[str]] = defaultdict(set)
    warnings: list[str] = []
    for item in files:
        if item.language != "python":
            continue
        try:
            tree = ast.parse(item.text, filename=item.rel)
        except SyntaxError as exc:
            warnings.append(f"{item.rel} 语法解析失败，跳过定义统计：{exc}")
            continue
        nodes = _iter_definition_nodes(tree)
        definition_tokens[item.rel] = Counter(node.name for node, _ in nodes)
        if any(marker in item.text for marker in _DYNAMIC_MARKERS):
            prefixes, suffixes = _dynamic_attr_edges(tree)
            for module_name, values in prefixes.items():
                dynamic_prefixes[module_name] |= values
            for module_name, values in suffixes.items():
                dynamic_suffixes[module_name] |= values
        for node, kind in nodes:
            span = (getattr(node, "end_lineno", None) or node.lineno) - node.lineno + 1
            if kind in {"class", "nested_class"}:
                if kind == "class" and item.category != "test":
                    definitions.append(Definition(
                        rel=item.rel, line=node.lineno, name=node.name, kind="class",
                        decorated=bool(node.decorator_list), area=_area(item.rel), lines=span,
                    ))
                continue
            functions.append(FunctionSpan(
                rel=item.rel, line=node.lineno, name=node.name, kind=kind,
                lines=span, category=item.category, area=_area(item.rel),
            ))
            if kind == "function" and item.category != "test":
                definitions.append(Definition(
                    rel=item.rel, line=node.lineno, name=node.name, kind="function",
                    decorated=bool(node.decorator_list), area=_area(item.rel), lines=span,
                ))
    return ParsedPython(
        definition_tokens=definition_tokens,
        definitions=definitions,
        functions=functions,
        dynamic_prefixes=dict(dynamic_prefixes),
        dynamic_suffixes=dict(dynamic_suffixes),
        warnings=warnings,
    )


def reference_counts(references: list[tuple[str, str]]) -> Counter:
    counts: Counter = Counter()
    for _, text in references:
        counts.update(_IDENTIFIER.findall(text))
    return counts


def unused_definitions(
    definitions: list[Definition],
    identifier_counts: Counter,
    definition_tokens: dict[str, Counter],
    *,
    dynamic_prefixes: dict[str, set[str]],
    dynamic_suffixes: dict[str, set[str]],
) -> list[Definition]:
    """判定模块级定义是否只有定义处出现，返回未使用定义。

    动态属性访问只在目标模块上按前缀/后缀豁免，实例属性拼接不参与。
    """
    definition_total: Counter = Counter()
    for per_file in definition_tokens.values():
        definition_total.update(per_file)
    unused: list[Definition] = []
    for definition in definitions:
        if definition.decorated or definition.rel.endswith("__init__.py"):
            continue
        if definition.name.startswith("__") and definition.name.endswith("__"):
            continue
        stem = definition.rel.rsplit("/", 1)[-1].removesuffix(".py")
        if any(definition.name.startswith(p) for p in dynamic_prefixes.get(stem, ())):
            continue
        if any(definition.name.endswith(s) for s in dynamic_suffixes.get(stem, ())):
            continue
        if identifier_counts[definition.name] - definition_total[definition.name] <= 0:
            unused.append(definition)
    unused.sort(key=lambda item: (item.area, item.rel, item.line, item.name))
    return unused
