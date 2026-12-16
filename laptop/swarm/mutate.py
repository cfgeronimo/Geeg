"""Mutation tool for the worker bank (SWARM_WORKER_DESIGN.md step 4). Standard library only.

mutants(src, n, seed) -> up to n distinct mutated copies of a Python source, each with exactly one change:
  comparison swap (< <=, > >=, == !=, in / not in), arithmetic swap (+ -, * //, % //), an int constant +-1,
  and/or swap, a dropped `not`, True/False swap, a slice bound +-1, a return of the first argument.
Every mutant compiles and differs from the source. Mutants are what a hidden test set must catch: a case is
kept only when its hidden tests fail at least 8 of 10 mutants (workerbank.check_case).
"""
from __future__ import annotations

import ast
import copy
import random

CMP = {ast.Lt: ast.LtE, ast.LtE: ast.Lt, ast.Gt: ast.GtE, ast.GtE: ast.Gt, ast.Eq: ast.NotEq, ast.NotEq: ast.Eq,
       ast.In: ast.NotIn, ast.NotIn: ast.In}
BIN = {ast.Add: ast.Sub, ast.Sub: ast.Add, ast.Mult: ast.FloorDiv, ast.FloorDiv: ast.Mult, ast.Mod: ast.FloorDiv}


def _sites(tree: ast.AST) -> list[tuple[str, int]]:
    """Every place one mutation can go, as (kind, index of the node in ast.walk order)."""
    out = []
    for i, node in enumerate(ast.walk(tree)):
        if isinstance(node, ast.Compare):
            for j, op in enumerate(node.ops):
                if type(op) in CMP:
                    out.append((f"cmp{j}", i))
        elif isinstance(node, ast.BinOp) and type(node.op) in BIN:
            out.append(("bin", i))
        elif isinstance(node, ast.AugAssign) and type(node.op) in BIN:
            out.append(("aug", i))
        elif isinstance(node, ast.Constant) and type(node.value) is int:
            out.append(("int+", i))
            out.append(("int-", i))
        elif isinstance(node, ast.Constant) and type(node.value) is bool:
            out.append(("bool", i))
        elif isinstance(node, ast.BoolOp):
            out.append(("boolop", i))
        elif isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
            out.append(("not", i))
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load):
            out.append(("name", i))
        if isinstance(node, ast.Return) and node.value is not None:
            out.append(("retnone", i))
        if isinstance(node, (ast.FunctionDef, ast.For, ast.While, ast.If)):
            for j in range(len(node.body)):
                if len(node.body) > 1:
                    out.append((f"del{j}", i))
    return out


def _apply(tree: ast.AST, kind: str, idx: int) -> ast.AST:
    t = copy.deepcopy(tree)
    nodes = list(ast.walk(t))
    node = nodes[idx]
    if kind == "name":                              # use another local name in its place
        names = sorted({n.id for n in nodes if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store)}
                       | {a.arg for n in nodes if isinstance(n, ast.FunctionDef) for a in n.args.args})
        others = [x for x in names if x != node.id]
        if not others:
            raise ValueError("no other name")
        node.id = others[(idx * 7) % len(others)]
        return t
    if kind == "retnone":
        node.value = ast.Constant(None)
        return t
    if kind.startswith("del"):                      # drop one statement of a block
        node.body.pop(int(kind[3:]))
        return t
    if kind.startswith("cmp"):
        j = int(kind[3:])
        node.ops[j] = CMP[type(node.ops[j])]()
    elif kind in ("bin", "aug"):
        node.op = BIN[type(node.op)]()
    elif kind == "int+":
        node.value += 1
    elif kind == "int-":
        node.value -= 1
    elif kind == "bool":
        node.value = not node.value
    elif kind == "boolop":
        node.op = ast.Or() if isinstance(node.op, ast.And) else ast.And()
    elif kind == "not":
        for parent in nodes:                       # replace `not x` with `x`
            for field, val in ast.iter_fields(parent):
                if val is node:
                    setattr(parent, field, node.operand)
                    return t
                if isinstance(val, list) and node in val:
                    val[val.index(node)] = node.operand
                    return t
    return t


def mutants(src: str, n: int = 10, seed: int = 0) -> list[str]:
    tree = ast.parse(src)
    base = ast.unparse(tree)
    sites = _sites(tree)
    random.Random(seed).shuffle(sites)
    out, seen = [], {base}
    for kind, idx in sites:
        try:
            m = ast.unparse(ast.fix_missing_locations(_apply(tree, kind, idx)))
            compile(m, "<mutant>", "exec")
        except (SyntaxError, ValueError, TypeError, AttributeError):
            continue
        if m not in seen:
            seen.add(m)
            out.append(m)
        if len(out) >= n:
            break
    return out
