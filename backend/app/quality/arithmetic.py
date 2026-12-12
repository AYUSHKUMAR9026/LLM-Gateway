"""Bounded arithmetic, without eval/exec, names, calls, powers or generated code."""

import ast
import math
import operator
import re
from collections.abc import Callable

OPERATORS: dict[type[ast.operator], Callable[[float, float], float]] = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod,
}


def compute(expression: str) -> float:
    if len(expression) > 256 or not re.fullmatch(r"[\d\s.+*/%()\-]+", expression):
        raise ValueError("unsupported_expression")
    tree = ast.parse(expression.strip(), mode="eval")
    if sum(1 for _ in ast.walk(tree)) > 64:
        raise ValueError("expression_too_large")

    def visit(node: ast.AST) -> float:
        if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
            result = float(node.value)
        elif isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.UAdd, ast.USub)):
            result = visit(node.operand) * (-1 if isinstance(node.op, ast.USub) else 1)
        elif isinstance(node, ast.BinOp) and type(node.op) in OPERATORS:
            result = OPERATORS[type(node.op)](visit(node.left), visit(node.right))
        else:
            raise ValueError("unsupported_node")
        if not math.isfinite(result) or abs(result) > 1e15:
            raise ValueError("number_out_of_bounds")
        return result

    return visit(tree.body)


def extract_expression(prompt: str) -> str | None:
    text = prompt.strip().lower().rstrip("?=").strip()
    text = re.sub(r"^(?:what is|calculate|compute|evaluate)\s+", "", text)
    if re.fullmatch(r"[\d\s.+*/%()\-]+", text) and re.search(r"[+*/%\-]", text):
        return text
    # Deliberately narrow: units, pronouns and multi-step stories are not inferred.
    match = re.fullmatch(r"the (sum|product|difference) of (\d+) and (\d+)", text)
    if match:
        operation, left, right = match.groups()
        return left + {"sum": "+", "product": "*", "difference": "-"}[operation] + right
    return None
