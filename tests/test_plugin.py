"""Loads the compiled plugin the way VirtualDJ does, through its C++ virtual tables."""
import ctypes as c
import os
import sys
import unittest
import uuid
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_server import ServerBase, server

DLL = Path(__file__).resolve().parent.parent / "plugin" / "build" / "VDJ Karaoke.dll"
P, S, HR = c.c_void_p, c.c_char_p, c.c_long
E_FAIL = -2147467259


class CppObject:
    """A C++ interface implemented in Python: an object whose first field points to its virtual table."""

    def __init__(self, *methods):
        self.functions = [prototype(lambda this, *args, f=f: f(*args)) for prototype, f in methods]
        self.table = (P * len(methods))(*[c.cast(f, P) for f in self.functions])
        self.memory = (P * 1)(c.addressof(self.table))
        self.address = c.addressof(self.memory)


def text(value):
    return value.decode("utf-8") if value is not None else None


@unittest.skipUnless(os.name == "nt" and DLL.exists(), "the plugin is not built")
class PluginTest(ServerBase):
    def setUp(self):
        super().setUp(port=server.PORT)
        library = c.WinDLL(str(DLL))
        library.DllGetClassObject.argtypes = [P, P, P]
        library.DllGetClassObject.restype = HR
        ids = [uuid.UUID(x).bytes_le for x in ("ED8A8D87-F4F9-4DCD-BD24-291412E93B60", "85d20f05-0ccf-4cab-aa50-1c04eab6b85d")]
        self.plugin = P()
        self.assertEqual(library.DllGetClassObject(ids[0], ids[1], c.byref(self.plugin)), 0)
        self.assertNotEqual(library.DllGetClassObject(ids[0], ids[0], c.byref(P())), 0)

    def method(self, slot, *types):
        table = c.cast(self.plugin, c.POINTER(c.POINTER(P))).contents
        function = c.WINFUNCTYPE(HR, P, *types)(table[slot])
        return lambda *args: function(self.plugin, *args)

    def tracks(self, slot, argument):
        rows, finished = [], []
        target = CppObject(
            (c.WINFUNCTYPE(None, P, *[S] * 9, c.c_float, c.c_float, c.c_int, c.c_int, c.c_bool, c.c_bool), lambda *a: rows.append(a)),
            (c.WINFUNCTYPE(None, P), lambda: finished.append(1)))
        result = self.method(slot, S, P)(argument.encode(), target.address)
        self.assertEqual(len(finished), 1)
        return result, rows

    def folders(self):
        found = []
        target = CppObject((c.WINFUNCTYPE(None, P, S, S), lambda i, n: found.append((text(i), text(n)))))
        self.assertEqual(self.method(14, P)(target.address), 0)
        return found

    def load(self, song_id):
        url, error = [], []
        strings = [CppObject((c.WINFUNCTYPE(None, P, S), lambda v, out=out: out.append(text(v)))) for out in (url, error)]
        result = self.method(13, S, P, P)(song_id.encode(), *[s.address for s in strings])
        return result, url, error

    def test_info(self):
        info = (P * 6)()
        self.assertEqual(self.method(1, P)(c.addressof(info)), 0)
        self.assertEqual(c.string_at(info[0]), b"VDJ Karaoke")

    def test_browse_search_and_load(self):
        folders = self.folders()
        self.assertEqual([n for _, n in folders], ["All songs", "Ready to play", "Italian"])
        result, rows = self.tracks(15, folders[2][0])
        self.assertEqual((result, [(text(r[1]), text(r[2])) for r in rows]), (0, [("Città vuota", "Mina")]))
        self.assertGreater(rows[0][9], 0)
        self.assertEqual(rows[0][13:], (True, True))
        self.assertEqual(len(self.tracks(11, "città")[1]), 1)
        result, url, error = self.load(text(rows[0][0]))
        self.assertEqual((result, error), (0, []))
        self.assertIn("/media/", url[0])

    def test_menus(self):
        for slot, count in ((16, 3), (18, 2)):
            entries = []
            target = CppObject((c.WINFUNCTYPE(None, P, S), lambda v: entries.append(text(v))))
            self.assertEqual(self.method(slot, S, P)(b"all", target.address), 0)
            self.assertEqual(len(entries), count)
        song_id = self.id("Waterloo")
        choose = self.method(17, S, c.c_size_t)
        self.assertEqual(choose(song_id.encode(), 0), 0)
        self.assertTrue(self.service.wait(song_id, 5))
        self.assertEqual(choose(song_id.encode(), 1), 0)
        self.assertTrue(self.service.wait(song_id, 5))
        self.assertEqual(self.order, ["Abba - Waterloo"] * 2)       # converted, then rebuilt
        italian = self.folders()[2][0]
        self.assertEqual(self.method(19, S, c.c_size_t)(italian.encode(), 0), 0)
        self.assertTrue(self.service.wait(self.id("Città vuota"), 5))
        self.assertEqual(self.order[2:], ["Mina - Città vuota"])    # only that folder

    def test_errors_reach_the_user(self):
        with mock.patch.dict(self.service.failed, clear=True):
            result, url, error = self.load("unknown")
            self.assertEqual((result, url, error), (E_FAIL, [], ["Unknown song. Refresh the list."]))
        self.http.shutdown()
        self.http.server_close()
        self.assertIn("start.bat", self.load("unknown")[2][0])
        self.assertIn("start.bat", self.folders()[0][1])
        self.assertEqual(self.tracks(15, "all"), (E_FAIL, []))


if __name__ == "__main__":
    unittest.main()
