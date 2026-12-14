import ast
import io
import tokenize

from radon.complexity import cc_visit_ast
from radon.metrics import h_visit_ast, mi_visit


def measure(raw):
    enc, _ = tokenize.detect_encoding(io.BytesIO(raw).readline)
    source = raw.decode(enc)
    tree = ast.parse(source)
    loops = (ast.For, ast.AsyncFor, ast.While)
    branches = (ast.If, ast.Match)
    controls = loops + branches + (ast.Try, ast.TryStar, ast.With, ast.AsyncWith)

    def depth(node):
        return int(isinstance(node, controls)) + max(
            (depth(child) for child in ast.iter_child_nodes(node)), default=0)

    def count(types):
        return sum(isinstance(n, types) for n in ast.walk(tree))

    return dict(functions=count((ast.FunctionDef, ast.AsyncFunctionDef)),
                classes=count(ast.ClassDef), imports=count((ast.Import, ast.ImportFrom)),
                loops=count(loops), branches=count(branches), depth=depth(tree),
                loc=len(source.splitlines()), mi=round(mi_visit(source, True), 3),
                volume=round(h_visit_ast(tree).total.volume, 3),
                max_cc=max((b.complexity for b in cc_visit_ast(tree)), default=None))
