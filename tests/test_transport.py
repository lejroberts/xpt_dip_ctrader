"""
The transport switch, and the recorder's isolation from order-sending code.

Both of these are claims the documentation makes. Claims in documentation rot;
these do not.
"""
import ast
import os
import subprocess
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(ROOT, "src")
sys.path.insert(0, SRC)

import mt5_transport                                    # noqa: E402
from mt5_transport import Mt5Error, open_terminal       # noqa: E402


TRADING_MODULES = ("ct_session", "mt5_session")
READ_ONLY_MODULES = ("ct_transport", "mt5_transport", "ct_reader", "mt5_reader")


class TestRecorderIsolation(unittest.TestCase):
    """`recorder.py` must have no path to placing an order — structurally, not
    by promise. It may not import either module that contains order code, and
    neither may anything it does import."""

    def imports_of(self, filename):
        with open(os.path.join(SRC, filename), encoding="utf-8") as fh:
            tree = ast.parse(fh.read())
        imported = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported.update(a.name for a in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported.add(node.module)
        return imported

    def test_recorder_does_not_import_a_trading_module(self):
        imported = self.imports_of("recorder.py")
        for mod in TRADING_MODULES:
            self.assertNotIn(mod, imported,
                             f"recorder.py imported {mod}, which can send orders")
        self.assertTrue(imported & set(READ_ONLY_MODULES),
                        "recorder.py imports no reader at all")

    def test_the_readers_do_not_import_a_trading_module(self):
        for reader in ("ct_reader.py", "mt5_reader.py"):
            imported = self.imports_of(reader)
            for mod in TRADING_MODULES:
                self.assertNotIn(mod, imported, f"{reader} imported {mod}")

    def test_recorder_pulls_in_no_trading_module_transitively(self):
        """Import it for real, in a clean interpreter, and look at sys.modules.
        A transitive import two levels down would show up here and nowhere else."""
        code = (
            "import sys, os;"
            f"sys.path.insert(0, {SRC!r});"
            "import recorder;"
            "print([m for m in ('ct_session','mt5_session') if m in sys.modules])"
        )
        out = subprocess.run([sys.executable, "-c", code],
                             capture_output=True, text=True, timeout=60)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(out.stdout.strip(), "[]",
                         "importing recorder pulled in order-sending code")

    def test_read_only_modules_reference_no_order_api(self):
        """Scan the parsed code, not the text.

        A substring scan fails on the docstrings that say "never calls
        order_send", which is exactly the sort of false alarm that gets a test
        deleted. Walking the AST looks at identifiers the module actually uses.
        """
        forbidden = {"order_send", "order_check",
                     "ProtoOANewOrderReq", "ProtoOAClosePositionReq",
                     "ProtoOAAmendPositionSLTPReq"}
        for name in READ_ONLY_MODULES + ("recorder",):
            with open(os.path.join(SRC, f"{name}.py"), encoding="utf-8") as fh:
                tree = ast.parse(fh.read())
            used = set()
            for node in ast.walk(tree):
                if isinstance(node, ast.Attribute):
                    used.add(node.attr)
                elif isinstance(node, ast.Name):
                    used.add(node.id)
                elif isinstance(node, ast.alias):
                    used.add(node.name.split(".")[-1])
                    if node.asname:
                        used.add(node.asname)
            overlap = used & forbidden
            self.assertFalse(overlap, f"{name}.py references {overlap}")

    def test_the_scan_would_actually_catch_something(self):
        """The guard above is only worth having if it fires. Prove it does."""
        tree = ast.parse("import mt5\ndef go():\n    mt5.order_send({})\n")
        used = {n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute)}
        self.assertIn("order_send", used)


class TestTransportSelection(unittest.TestCase):

    def setUp(self):
        self._saved = {k: os.environ.get(k) for k in
                       ("MT5_TRANSPORT", "MT5_BRIDGE_HOST", "MT5_BRIDGE_PORT")}

    def tearDown(self):
        for k, v in self._saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        sys.modules.pop("MetaTrader5", None)

    def test_default_is_native(self):
        os.environ.pop("MT5_TRANSPORT", None)
        sentinel = type("M", (), {"marker": True})
        sys.modules["MetaTrader5"] = sentinel
        self.assertIs(open_terminal(log=lambda m: None), sentinel)

    def test_native_without_the_package_says_what_to_do_on_linux(self):
        os.environ["MT5_TRANSPORT"] = "native"
        sys.modules.pop("MetaTrader5", None)
        # Make the import fail deterministically even on a Windows dev box.
        import builtins
        real = builtins.__import__

        def blocked(name, *a, **kw):
            if name == "MetaTrader5":
                raise ImportError("blocked for the test")
            return real(name, *a, **kw)

        builtins.__import__ = blocked
        try:
            with self.assertRaises(Mt5Error) as ctx:
                open_terminal(log=lambda m: None)
        finally:
            builtins.__import__ = real
        msg = str(ctx.exception)
        self.assertIn("MT5_TRANSPORT=bridge", msg)
        self.assertIn("Wine", msg)

    def test_unknown_transport_is_rejected(self):
        os.environ["MT5_TRANSPORT"] = "carrier-pigeon"
        with self.assertRaises(Mt5Error) as ctx:
            open_terminal(log=lambda m: None)
        self.assertIn("expected 'native' or 'bridge'", str(ctx.exception))

    def test_bridge_without_the_client_names_the_fix(self):
        os.environ["MT5_TRANSPORT"] = "bridge"
        import builtins
        real = builtins.__import__

        def blocked(name, *a, **kw):
            if name == "mt5linux":
                raise ImportError("blocked for the test")
            return real(name, *a, **kw)

        builtins.__import__ = blocked
        try:
            with self.assertRaises(Mt5Error) as ctx:
                open_terminal(log=lambda m: None)
        finally:
            builtins.__import__ = real
        self.assertIn("pip install mt5linux", str(ctx.exception))

    def test_bridge_unreachable_points_at_the_wine_side(self):
        os.environ["MT5_TRANSPORT"] = "bridge"
        os.environ["MT5_BRIDGE_PORT"] = "1"     # nothing listens here
        fake_client = type("mod", (), {})()

        class Boom:
            def __init__(self, *a, **kw):
                raise ConnectionRefusedError("nope")

        fake_client.MetaTrader5 = Boom
        sys.modules["mt5linux"] = fake_client
        try:
            with self.assertRaises(Mt5Error) as ctx:
                open_terminal(log=lambda m: None)
            self.assertIn("Is the Wine", str(ctx.exception))
        finally:
            sys.modules.pop("mt5linux", None)


class TestMaterialise(unittest.TestCase):

    def test_local_objects_pass_straight_through(self):
        for value in ([1, 2, 3], None, "x", 4.5, {"a": 1}):
            self.assertIs(mt5_transport.materialise(value), value)


if __name__ == "__main__":
    unittest.main(verbosity=2)
