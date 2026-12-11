"""The demo warehouse's own wiring. Everything demo-specific lives here or in
semantic-demo/ — never in the product query path."""
from packages.query.ask import ask as _ask
from .registry import demo_compiler

def demo_ask(question, **kw):
    kw.setdefault("extra_compiler", demo_compiler)
    return _ask(question, **kw)
