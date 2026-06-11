from base64 import decodebytes
from binascii import crc32
from collections.abc import Mapping
from collections.abc import Set
from pickle import dumps
from struct import pack
from sys import executable
from tempfile import TemporaryDirectory
from unittest import TestCase

from virtual_path_lib import VirtualPath

from atomic_filesystem_lib import File
from atomic_filesystem_lib import FilesystemProtocol
from atomic_filesystem_lib import Folder
from atomic_filesystem_lib import FolderData
from atomic_filesystem_lib import FolderSearchItem
from atomic_filesystem_lib import FolderSearchResult
from atomic_filesystem_lib import MemoryFilesystem
from atomic_filesystem_lib import RealFilesystem


class _A:
    FILE: str = "file"


def _file(crc: int = 0, size: int = 0, time: int = 0) -> File:
    return File(crc, size, time)


def _file_data(file: File) -> int:
    return file.hash


def _folder(data: dict | None = None) -> Folder:
    return Folder.create_from_folder_data(_folder_da(data))


def _folder_da(data: dict | None = None) -> FolderData:
    result = FolderData()
    for k, v in (dict() if data is None else data).items():
        p = _path(k)
        if isinstance(v, bytes):
            result.files[p] = _file(crc32(v), len(v))
        elif isinstance(v, int):
            result.files[p] = _file(v)
        else:
            result.folders[p] = _folder_da(v)
    return result


def _folder_data(data: Folder) -> dict:
    result = dict()
    for k, v in data.files.items():
        result[str(k)] = v.hash
    for k, v in data.folders.items():
        result[str(k)] = _folder_data(v)
    return result


def _folder_search_item(
    file: int | None = None,
    folder: dict | None = None,
    path: str = "a",
    tag: str = "",
) -> FolderSearchItem:
    return FolderSearchItem(
        None if file is None else _file(file),
        None if folder is None else _folder(folder),
        _path(path),
        tag,
    )


def _folder_search_item_data(
    item: FolderSearchItem,
) -> tuple[str, int | dict, str]:
    try:
        return str(item.path), _file_data(item.file), item.tag
    except IsADirectoryError:
        return str(item.path), _folder_data(item.folder), item.tag


def _folder_search_result(
    files: list[tuple[str, int]] | None = None,
    folders: list[tuple[str, dict]] | None = None,
    tag: str = "",
) -> FolderSearchResult:
    return FolderSearchResult(
        (
            list()
            if files is None
            else list(
                map(
                    lambda x: (
                        _path(x[0]),
                        _file(x[1]),
                    ),
                    files,
                )
            )
        ),
        (
            list()
            if folders is None
            else list(
                map(
                    lambda x: (
                        _path(x[0]),
                        _folder(x[1]),
                    ),
                    folders,
                )
            )
        ),
        tag,
    )


def _path(data: str = "1") -> VirtualPath:
    return VirtualPath(data)


def _simplify(data: object) -> object:
    if isinstance(data, File):
        return data.size
    if isinstance(data, Folder):
        value = dict()
        for path, file in data.files.items():
            value[str(path)] = _simplify(file)
        for path, folder in data.folders.items():
            value[str(path)] = _simplify(folder)
        return value
    if isinstance(data, Mapping):
        return {_simplify(k): _simplify(v) for k, v in data.items()}
    if isinstance(data, VirtualPath):
        return str(data)
    if isinstance(data, Set):
        return {_simplify(v) for v in data}
    return data


class FilesystemProtocolTest(TestCase):
    def assertFolder(self, expected: dict[str, bytes | None]) -> None:
        self.assertScanFolder(
            expected,
            self.get_testing().scan_folder(self.get_root()),
        )

    def assertScanFolder(
        self,
        expected: dict[str, bytes | None],
        actual: Folder,
    ) -> None:
        def convert(
            folder: Folder,
            prefix: VirtualPath,
            out: dict[str, tuple[int, int] | None],
        ) -> None:
            for file_name, file_info in folder.files.items():
                if file_name.basename == "crc_cache.bin":
                    continue
                out[str(prefix.join(file_name))] = (
                    file_info.crc,
                    file_info.size,
                )
            for folder_name, child_folder in folder.folders.items():
                out[str(prefix.join(folder_name))] = None
                convert(child_folder, prefix.join(folder_name), out)

        result: dict[str, bytes | None] = dict()

        convert(actual, VirtualPath(), result)

        expected_data: dict[str, tuple[int, int] | None] = dict()

        for x, y in expected.items():
            if y is None:
                expected_data[x] = None
            else:
                expected_data[x] = (crc32(y), len(y))

        self.assertEqual(expected_data, result)

    def get_arc(self) -> VirtualPath:
        return self.get_root().append("arc%s" % self.get_archive_extension())

    def get_archive_extension(self) -> str:
        raise NotImplementedError()

    def get_dst(self) -> VirtualPath:
        return self.get_root().append("dst")

    def get_root(self) -> VirtualPath:
        raise NotImplementedError()

    def get_src(self, child: str = "") -> VirtualPath:
        result = self.get_root().append("src")
        if child != "":
            result = result.append(child)
        return result

    def get_testing(self) -> FilesystemProtocol:
        raise NotImplementedError()

    def setUp(self):
        super().setUp()
        if type(self) is FilesystemProtocolTest:
            self.skipTest("Protocol test")

    def test_copy_file_should_can_rollback(self) -> None:
        testing = self.get_testing()
        testing.create_file(self.get_src(), b"")
        testing.copy_file(self.get_src(), self.get_dst())
        testing.create_folder(self.get_src())
        try:
            testing.commit()
        except FileExistsError:
            pass
        self.assertFolder(dict())

    def test_copy_file_should_copy_file(self) -> None:
        testing = self.get_testing()
        testing.create_file(self.get_src(), b"1")
        testing.commit()
        testing.copy_file(self.get_src(), self.get_dst())
        testing.commit()
        self.assertFolder(
            {
                "src": b"1",
                "dst": b"1",
            }
        )

    def test_copy_file_should_fail_if_dst_file(self) -> None:
        testing = self.get_testing()
        testing.create_file(self.get_src(), b"")
        testing.create_file(self.get_dst(), b"")
        testing.commit()
        testing.copy_file(self.get_src(), self.get_dst())
        with self.assertRaises(FileExistsError):
            testing.commit()

    def test_copy_file_should_fail_if_dst_folder(self) -> None:
        testing = self.get_testing()
        testing.create_file(self.get_src(), b"")
        testing.create_folder(self.get_dst())
        testing.commit()
        testing.copy_file(self.get_src(), self.get_dst())
        with self.assertRaises(FileExistsError):
            testing.commit()

    def test_copy_file_should_fail_if_dst_parent_file(self) -> None:
        testing = self.get_testing()
        testing.create_file(self.get_src(), b"")
        testing.create_file(self.get_dst(), b"")
        testing.commit()
        testing.copy_file(self.get_src(), self.get_dst().append("a"))
        with self.assertRaises(NotADirectoryError):
            testing.commit()

    def test_copy_file_should_fail_if_dst_parent_missing(self) -> None:
        testing = self.get_testing()
        testing.create_file(self.get_src(), b"")
        testing.commit()
        testing.copy_file(self.get_src(), self.get_dst().append("a"))
        with self.assertRaises(FileNotFoundError):
            testing.commit()

    def test_copy_file_should_fail_if_src_folder(self) -> None:
        testing = self.get_testing()
        testing.create_folder(self.get_src())
        testing.commit()
        testing.copy_file(self.get_src(), self.get_dst())
        with self.assertRaises(IsADirectoryError):
            testing.commit()

    def test_copy_file_should_fail_if_src_missing(self) -> None:
        testing = self.get_testing()
        testing.copy_file(self.get_src(), self.get_dst())
        with self.assertRaises(FileNotFoundError):
            testing.commit()

    def test_copy_file_should_fail_if_src_parent_file(self) -> None:
        testing = self.get_testing()
        testing.create_file(self.get_src(), b"")
        testing.commit()
        testing.copy_file(self.get_src().append("a"), self.get_dst())
        with self.assertRaises(NotADirectoryError):
            testing.commit()

    def test_copy_file_should_fail_if_src_parent_missing(self) -> None:
        testing = self.get_testing()
        testing.copy_file(self.get_src().append("a"), self.get_dst())
        with self.assertRaises(FileNotFoundError):
            testing.commit()

    def test_copy_folder(self) -> None:
        fs = self.get_testing()
        fs.create_folder(self.get_src())
        fs.create_folder(self.get_src("a"))
        fs.create_folder(self.get_src("a/aa"))
        fs.create_folder(self.get_src("a/ab"))
        fs.create_folder(self.get_src("b"))
        fs.create_file(self.get_src("a/aa/aac"), b"1")
        fs.create_file(self.get_src("a/ac"), b"2")
        fs.create_file(self.get_src("c"), b"3")
        fs.copy_folder(
            self.get_src("a"),
            self.get_dst(),
            _folder(
                {
                    "aa": {
                        "aac": 1,
                    },
                    "ab": {},
                    "ac": 2,
                }
            ),
        )
        fs.commit()
        self.assertFolder(
            {
                "dst": None,
                "dst/aa": None,
                "dst/aa/aac": b"1",
                "dst/ab": None,
                "dst/ac": b"2",
                "src": None,
                "src/a": None,
                "src/a/aa": None,
                "src/a/aa/aac": b"1",
                "src/a/ab": None,
                "src/a/ac": b"2",
                "src/b": None,
                "src/c": b"3",
            }
        )

    def test_create_archive_folder(self) -> None:
        fs = self.get_testing()
        fs.create_folder(self.get_src())
        fs.create_folder(self.get_src("a"))
        fs.create_folder(self.get_src("a/aa"))
        fs.create_folder(self.get_src("a/ab"))
        fs.create_folder(self.get_src("b"))
        fs.create_file(self.get_src("a/aa/aac"), b"1")
        fs.create_file(self.get_src("a/ac"), b"2")
        fs.create_file(self.get_src("c"), b"3")
        fs.create_archive_folder(
            self.get_arc(),
            self.get_src("a"),
            _path(),
            _folder(
                {
                    "aa": {
                        "aac": b"1",
                    },
                    "ab": {},
                    "ac": b"2",
                }
            ),
        )
        fs.commit()

    def test_create_archive_should_can_rollback(self) -> None:
        testing = self.get_testing()
        testing.create_file(self.get_src(), b"1")
        testing.create_archive(
            self.get_arc(),
            {
                self.get_src().leaf.append("a"): self.get_src(),
            },
        )
        testing.create_folder(self.get_arc())
        try:
            testing.commit()
        except FileExistsError:
            pass
        self.assertFolder(dict())

    def test_create_archive_should_create_archive(self) -> None:
        testing = self.get_testing()
        testing.create_file(self.get_src(), b"1")
        testing.create_archive(
            self.get_arc(),
            {
                self.get_src().leaf.append("a"): self.get_src(),
            },
        )
        testing.commit()
        self.assertScanFolder(
            {
                "src": None,
                "src/a": b"1",
            },
            testing.scan_archive(self.get_arc()),
        )

    def test_create_archive_should_fail_if_arc_empty(self) -> None:
        testing = self.get_testing()
        testing.create_archive(self.get_arc(), dict())
        with self.assertRaises(RuntimeError):
            testing.commit()

    def test_create_archive_should_fail_if_arc_extension_wrong(self) -> None:
        testing = self.get_testing()
        testing.create_file(self.get_src(), b"")
        testing.create_archive(
            self.get_root().append("a.txt"),
            {
                self.get_src().leaf: self.get_src(),
            },
        )
        with self.assertRaises(RuntimeError):
            testing.commit()

    def test_create_archive_should_fail_if_arc_file(self) -> None:
        testing = self.get_testing()
        testing.create_file(self.get_src(), b"")
        testing.create_file(self.get_arc(), b"")
        testing.create_archive(
            self.get_arc(),
            {
                self.get_src().leaf: self.get_src(),
            },
        )
        with self.assertRaises(FileExistsError):
            testing.commit()

    def test_create_archive_should_fail_if_arc_folder(self) -> None:
        testing = self.get_testing()
        testing.create_file(self.get_src(), b"")
        testing.create_folder(self.get_arc())
        testing.create_archive(
            self.get_arc(),
            {
                self.get_src().leaf: self.get_src(),
            },
        )
        with self.assertRaises(FileExistsError):
            testing.commit()

    def test_create_archive_should_fail_if_arc_parent_is_file(self) -> None:
        testing = self.get_testing()
        testing.create_file(self.get_src(), b"")
        testing.create_file(self.get_dst(), b"")
        testing.create_archive(
            self.get_dst().join(self.get_arc().leaf),
            {
                self.get_src().leaf: self.get_src(),
            },
        )
        with self.assertRaises(NotADirectoryError):
            testing.commit()

    def test_create_archive_should_fail_if_arc_parent_is_missing(self) -> None:
        testing = self.get_testing()
        testing.create_file(self.get_src(), b"")
        testing.create_archive(
            self.get_dst().join(self.get_arc().leaf),
            {
                self.get_src().leaf: self.get_src(),
            },
        )
        with self.assertRaises(FileNotFoundError):
            testing.commit()

    def test_create_archive_should_fail_if_src_folder(self) -> None:
        testing = self.get_testing()
        testing.create_folder(self.get_src())
        testing.create_archive(
            self.get_arc(),
            {
                self.get_src().leaf: self.get_src(),
            },
        )
        with self.assertRaises(IsADirectoryError):
            testing.commit()

    def test_create_archive_should_fail_if_src_missing(self) -> None:
        testing = self.get_testing()
        testing.create_archive(
            self.get_arc(),
            {
                self.get_src().leaf: self.get_src(),
            },
        )
        with self.assertRaises(FileNotFoundError):
            testing.commit()

    def test_create_archive_should_fail_if_src_parent_file(self) -> None:
        testing = self.get_testing()
        testing.create_file(self.get_src(), b"")
        testing.create_archive(
            self.get_arc(),
            {
                self.get_src().leaf: self.get_src().append("a"),
            },
        )
        with self.assertRaises(NotADirectoryError):
            testing.commit()

    def test_create_archive_should_fail_if_src_parent_missing(self) -> None:
        testing = self.get_testing()
        testing.create_archive(
            self.get_arc(),
            {
                self.get_src().leaf: self.get_src().append("a"),
            },
        )
        with self.assertRaises(FileNotFoundError):
            testing.commit()

    def test_create_file_should_can_rollback(self) -> None:
        testing = self.get_testing()
        testing.create_file(self.get_src(), "1")
        testing.delete_file(self.get_dst())
        try:
            testing.commit()
        except FileNotFoundError:
            pass
        self.assertFolder(dict())

    def test_create_file_should_create_file(self) -> None:
        testing = self.get_testing()
        testing.create_file(self.get_src(), "1")
        testing.commit()
        self.assertFolder({"src": b"1"})

    def test_create_file_should_fail_if_exists(self) -> None:
        testing = self.get_testing()
        testing.create_file(self.get_src(), "1")
        testing.create_file(self.get_src(), "1")
        with self.assertRaises(FileExistsError):
            testing.commit()

    def test_create_file_should_fail_if_folder(self) -> None:
        testing = self.get_testing()
        testing.create_folder(self.get_src())
        testing.create_file(self.get_src(), "1")
        with self.assertRaises(FileExistsError):
            testing.commit()

    def test_create_file_should_write_bytes(self) -> None:
        testing = self.get_testing()
        testing.create_file(self.get_src(), b"1")
        testing.commit()
        self.assertEqual(b"1", b"".join(testing.load_file(self.get_src())))

    def test_create_file_should_write_list(self) -> None:
        testing = self.get_testing()
        testing.create_file(self.get_src(), [b"1", "2"])
        testing.commit()
        self.assertEqual(b"12", b"".join(testing.load_file(self.get_src())))

    def test_create_file_should_write_str(self) -> None:
        testing = self.get_testing()
        testing.create_file(self.get_src(), "1")
        testing.commit()
        self.assertEqual(b"1", b"".join(testing.load_file(self.get_src())))

    def test_create_folder_should_can_rollback(self) -> None:
        testing = self.get_testing()
        testing.create_folder(self.get_src())
        testing.delete_file(self.get_dst())
        try:
            testing.commit()
        except FileNotFoundError:
            pass
        self.assertFolder(dict())

    def test_create_folder_should_create_folder(self) -> None:
        testing = self.get_testing()
        testing.create_folder(self.get_src())
        testing.commit()
        self.assertFolder({"src": None})

    def test_create_folder_should_fail_if_exists(self) -> None:
        testing = self.get_testing()
        testing.create_folder(self.get_src())
        testing.create_folder(self.get_src())
        with self.assertRaises(FileExistsError):
            testing.commit()

    def test_create_folder_should_fail_if_file(self) -> None:
        testing = self.get_testing()
        testing.create_file(self.get_src(), "1")
        testing.create_folder(self.get_src())
        with self.assertRaises(FileExistsError):
            testing.commit()

    def test_delete_fild_should_delete_file(self) -> None:
        testing = self.get_testing()
        testing.create_file(self.get_src(), "1")
        testing.delete_file(self.get_src())
        testing.commit()
        self.assertFolder(dict())

    def test_delete_file_should_can_rollback(self) -> None:
        testing = self.get_testing()
        testing.create_file(self.get_src(), "1")
        testing.delete_file(self.get_src())
        testing.delete_file(self.get_dst())
        try:
            testing.commit()
        except FileNotFoundError:
            pass
        self.assertFolder(dict())

    def test_delete_file_should_can_rollback_skipped(self) -> None:
        testing = self.get_testing()
        testing.delete_file(self.get_src(), True)
        testing.delete_file(self.get_dst())
        try:
            testing.commit()
        except FileNotFoundError:
            pass
        self.assertFolder(dict())

    def test_delete_file_should_fail_if_folder(self) -> None:
        testing = self.get_testing()
        testing.create_folder(self.get_src())
        testing.delete_file(self.get_src())
        with self.assertRaises(IsADirectoryError):
            testing.commit()

    def test_delete_file_should_fail_if_missing(self) -> None:
        testing = self.get_testing()
        testing.delete_file(self.get_src())
        with self.assertRaises(FileNotFoundError):
            testing.commit()

    def test_delete_file_should_skip_missing(self) -> None:
        testing = self.get_testing()
        testing.delete_file(self.get_src(), skip_missing=True)
        testing.commit()
        self.assertFolder(dict())

    def test_delete_folder_content(self) -> None:
        testing = self.get_testing()
        testing.create_folder(self.get_dst())
        testing.create_folder(self.get_dst().append("a"))
        testing.create_folder(self.get_dst().append("A"))
        testing.create_folder(self.get_dst().append("A/AB"))
        testing.create_folder(self.get_dst().append("A/AC"))
        testing.create_file(self.get_dst().append("A/AA"), b"1")
        testing.create_file(self.get_dst().append("A/AB/ABA"), b"2")
        testing.commit()
        folder = testing.scan_folder(self.get_dst().append("A"))
        testing.delete_folder_content(self.get_dst().append("A"), folder)
        testing.commit()
        self.assertFolder({"dst": None, "dst/a": None, "dst/A": None})

    def test_delete_folder_should_can_rollback(self) -> None:
        testing = self.get_testing()
        testing.create_folder(self.get_src())
        testing.commit()
        testing.delete_folder(self.get_src())
        testing.delete_folder(self.get_dst())
        try:
            testing.commit()
        except FileNotFoundError:
            pass
        self.assertFolder({"src": None})

    def test_delete_folder_should_delete_folder(self) -> None:
        testing = self.get_testing()
        testing.create_folder(self.get_src())
        testing.delete_folder(self.get_src())
        testing.commit()
        self.assertFolder(dict())

    def test_delete_folder_should_fail_if_file(self) -> None:
        testing = self.get_testing()
        testing.create_file(self.get_src(), "1")
        testing.delete_folder(self.get_src())
        with self.assertRaises(NotADirectoryError):
            testing.commit()

    def test_delete_folder_should_fail_if_has_files(self) -> None:
        testing = self.get_testing()
        testing.create_folder(self.get_src())
        testing.create_file(self.get_src().append("x"), b"1")
        testing.delete_folder(self.get_src())
        with self.assertRaises(Exception):
            testing.commit()

    def test_delete_folder_should_fail_if_has_folders(self) -> None:
        testing = self.get_testing()
        testing.create_folder(self.get_src())
        testing.create_folder(self.get_src().append("x"))
        testing.delete_folder(self.get_src())
        with self.assertRaises(Exception):
            testing.commit()

    def test_delete_folder_should_fail_if_missing(self) -> None:
        testing = self.get_testing()
        testing.delete_folder(self.get_src())
        with self.assertRaises(FileNotFoundError):
            testing.commit()

    def test_extract_archive_folder(self) -> None:
        fs = self.get_testing()
        fs.create_folder(self.get_src())
        fs.create_folder(self.get_src("a"))
        fs.create_folder(self.get_src("a/aa"))
        fs.create_folder(self.get_src("a/ab"))
        fs.create_folder(self.get_src("b"))
        fs.create_file(self.get_src("a/aa/aaa"), b"1")
        fs.create_file(self.get_src("a/ac"), b"2")
        fs.create_file(self.get_src("b/ba"), b"3")
        fs.create_file(self.get_src("c"), b"4")
        fs.create_archive(
            self.get_arc(),
            {
                _path("a/aa/aaa"): self.get_src("a/aa/aaa"),
                _path("a/ac"): self.get_src("a/ac"),
                _path("b/ba"): self.get_src("b/ba"),
                _path("c"): self.get_src("c"),
            },
        )
        fs.delete_file(self.get_src("a/aa/aaa"))
        fs.delete_file(self.get_src("a/ac"))
        fs.delete_file(self.get_src("b/ba"))
        fs.delete_file(self.get_src("c"))
        fs.delete_folder(self.get_src("b"))
        fs.delete_folder(self.get_src("a/ab"))
        fs.delete_folder(self.get_src("a/aa"))
        fs.delete_folder(self.get_src("a"))
        fs.delete_folder(self.get_src())
        fs.create_folder(self.get_dst())
        fs.extract_archive_folder(
            self.get_arc(),
            _path("a"),
            self.get_dst(),
            _folder(
                {
                    "aa": {"aaa": 1},
                    "ab": {},
                    "ac": 2,
                }
            ),
        )
        fs.delete_file(self.get_arc())
        fs.commit()
        self.assertFolder(
            {
                "dst": None,
                "dst/aa": None,
                "dst/aa/aaa": b"1",
                "dst/ac": b"2",
            }
        )

    def test_extract_archive_should_can_rollback(self) -> None:
        testing = self.get_testing()
        testing.create_file(self.get_src(), b"1")
        testing.create_archive(
            self.get_arc(),
            {
                _path("a.txt"): self.get_src(),
            },
        )
        testing.extract_archive(
            self.get_arc(),
            {
                _path("a.txt"): self.get_dst(),
            },
        )
        testing.delete_folder(self.get_root().append("no"))
        try:
            testing.commit()
        except FileNotFoundError:
            pass
        self.assertFolder(dict())

    def test_extract_archive_should_do_nothing_if_no_files(self) -> None:
        testing = self.get_testing()
        testing.extract_archive(self.get_src(), dict())
        testing.commit()
        self.assertFolder(dict())

    def test_extract_archive_should_extract_archive(self) -> None:
        x = self.get_root().append("x")
        y = self.get_root().append("y")
        testing = self.get_testing()
        testing.create_file(x, b"a")
        testing.create_file(y, b"")
        testing.create_archive(
            self.get_arc(),
            {
                _path("a.txt"): x,
                _path("a/A.txt"): x,
                _path("a/aa/aaa.txt"): y,
            },
        )
        testing.create_folder(self.get_dst())
        testing.extract_archive(
            self.get_arc(),
            {
                _path("a.txt"): self.get_dst().append("f1"),
                _path("a/A.txt"): self.get_dst().append("f2"),
                _path("a/aa/aaa.txt"): self.get_dst().append("f3"),
            },
        )
        testing.delete_file(self.get_arc())
        testing.delete_file(x)
        testing.delete_file(y)
        testing.commit()
        self.assertFolder(
            {
                "dst": None,
                "dst/f1": b"a",
                "dst/f2": b"a",
                "dst/f3": b"",
            }
        )

    def test_extract_archive_should_fail_if_arc_is_folder(self) -> None:
        testing = self.get_testing()
        testing.create_folder(self.get_src())
        testing.create_folder(self.get_dst())
        testing.commit()
        testing.extract_archive(
            self.get_src(),
            {
                _path("a"): self.get_root().append("b"),
            },
        )
        with self.assertRaises(IsADirectoryError):
            testing.commit()

    def test_extract_archive_should_fail_if_arc_is_not_exists(self) -> None:
        testing = self.get_testing()
        testing.create_folder(self.get_dst())
        testing.commit()
        testing.extract_archive(
            self.get_src(),
            {
                _path("a"): self.get_root().append("b"),
            },
        )
        with self.assertRaises(FileNotFoundError):
            testing.commit()

    def test_load_file_should_fail_if_not_committed(self) -> None:
        testing = self.get_testing()
        testing.create_file(self.get_src(), b"")
        with self.assertRaises(RuntimeError):
            testing.load_file(self.get_src())

    def test_load_file_should_fail_if_not_exists(self) -> None:
        testing = self.get_testing()
        with self.assertRaises(FileNotFoundError):
            testing.load_file(self.get_src())

    def test_load_file_should_fail_if_not_file(self) -> None:
        testing = self.get_testing()
        testing.create_folder(self.get_src())
        testing.commit()
        with self.assertRaises(IsADirectoryError):
            testing.load_file(self.get_src())

    def test_load_file_should_read_big_file(self) -> None:
        testing = self.get_testing()
        testing.create_file(self.get_src(), b"1" * 1_000_001)
        testing.commit()
        self.assertEqual(
            b"1" * 1_000_001,
            b"".join(testing.load_file(self.get_src())),
        )

    def test_load_file_should_read_empty_file(self) -> None:
        testing = self.get_testing()
        testing.create_file(self.get_src(), b"")
        testing.commit()
        self.assertEqual([], list(testing.load_file(self.get_src())))

    def test_load_file_should_read_small_file(self) -> None:
        testing = self.get_testing()
        testing.create_file(self.get_src(), b"1")
        testing.commit()
        self.assertEqual([b"1"], list(testing.load_file(self.get_src())))

    def test_move_file_should_can_rollback(self) -> None:
        testing = self.get_testing()
        testing.create_file(self.get_src(), b"")
        testing.move_file(self.get_src(), self.get_dst())
        testing.delete_folder(self.get_root().append("no"))
        try:
            testing.commit()
        except FileNotFoundError:
            pass
        self.assertFolder(dict())

    def test_move_file_should_fail_if_exists_file(self) -> None:
        testing = self.get_testing()
        testing.create_file(self.get_src(), "1")
        testing.create_file(self.get_dst(), "2")
        testing.move_file(self.get_src(), self.get_dst())
        with self.assertRaises(FileExistsError):
            testing.commit()

    def test_move_file_should_fail_if_exists_folder(self) -> None:
        testing = self.get_testing()
        testing.create_file(self.get_src(), "1")
        testing.create_folder(self.get_dst())
        testing.move_file(self.get_src(), self.get_dst())
        with self.assertRaises(FileExistsError):
            testing.commit()

    def test_move_file_should_fail_if_folder(self) -> None:
        testing = self.get_testing()
        testing.create_folder(self.get_src())
        testing.move_file(self.get_src(), self.get_dst())
        with self.assertRaises(IsADirectoryError):
            testing.commit()

    def test_move_file_should_fail_if_missing(self) -> None:
        testing = self.get_testing()
        testing.move_file(self.get_src(), self.get_dst())
        with self.assertRaises(FileNotFoundError):
            testing.commit()

    def test_move_file_should_fail_if_missing_parent(self) -> None:
        testing = self.get_testing()
        testing.create_file(self.get_src(), "1")
        testing.move_file(self.get_src(), self.get_dst().append("res"))
        with self.assertRaises(FileNotFoundError):
            testing.commit()

    def test_move_file_should_rename_file(self) -> None:
        testing = self.get_testing()
        testing.create_file(self.get_src(), "1")
        testing.move_file(self.get_src(), self.get_dst())
        testing.commit()
        self.assertFolder({"dst": b"1"})

    def test_move_folder_content(self) -> None:
        fs = self.get_testing()
        fs.create_folder(self.get_src())
        fs.create_folder(self.get_src("a"))
        fs.create_folder(self.get_src("a/aa"))
        fs.create_folder(self.get_src("a/ab"))
        fs.create_folder(self.get_src("b"))
        fs.create_file(self.get_src("a/aa/aac"), b"1")
        fs.create_file(self.get_src("a/ac"), b"2")
        fs.create_file(self.get_src("c"), b"3")
        fs.move_folder_content(
            self.get_src("a"),
            self.get_dst(),
            _folder(
                {
                    "aa": {
                        "aac": 1,
                    },
                    "ab": {},
                    "ac": 2,
                }
            ),
        )
        fs.commit()
        self.assertFolder(
            {
                "dst": None,
                "dst/aa": None,
                "dst/aa/aac": b"1",
                "dst/ab": None,
                "dst/ac": b"2",
                "src": None,
                "src/b": None,
                "src/c": b"3",
            }
        )

    def test_move_folder_should_can_rollback(self) -> None:
        testing = self.get_testing()
        testing.create_folder(self.get_src())
        testing.move_folder(self.get_src(), self.get_dst())
        testing.delete_folder(self.get_root().append("no"))
        try:
            testing.commit()
        except FileNotFoundError:
            pass
        self.assertFolder(dict())

    def test_move_folder_should_fail_if_exists_file(self) -> None:
        testing = self.get_testing()
        testing.create_folder(self.get_src())
        testing.create_file(self.get_dst(), "1")
        testing.move_folder(self.get_src(), self.get_dst())
        with self.assertRaises(FileExistsError):
            testing.commit()

    def test_move_folder_should_fail_if_exists_folder(self) -> None:
        testing = self.get_testing()
        testing.create_folder(self.get_src())
        testing.create_folder(self.get_dst())
        testing.move_folder(self.get_src(), self.get_dst())
        with self.assertRaises(FileExistsError):
            testing.commit()

    def test_move_folder_should_fail_if_file(self) -> None:
        testing = self.get_testing()
        testing.create_file(self.get_src(), "1")
        testing.move_folder(self.get_src(), self.get_dst())
        with self.assertRaises(NotADirectoryError):
            testing.commit()

    def test_move_folder_should_fail_if_missing(self) -> None:
        testing = self.get_testing()
        testing.move_folder(self.get_src(), self.get_dst())
        with self.assertRaises(FileNotFoundError):
            testing.commit()

    def test_move_folder_should_fail_if_missing_parent(self) -> None:
        testing = self.get_testing()
        testing.create_folder(self.get_src())
        testing.move_folder(self.get_src(), self.get_dst().append("res"))
        with self.assertRaises(FileNotFoundError):
            testing.commit()

    def test_move_folder_should_rename_folder(self) -> None:
        testing = self.get_testing()
        testing.create_folder(self.get_src())
        testing.move_folder(self.get_src(), self.get_dst())
        testing.commit()
        self.assertFolder({"dst": None})

    def test_save_file_should_create_file_with_bytes(self) -> None:
        testing = self.get_testing()
        testing.save_file(self.get_src(), b"1")
        testing.commit()
        self.assertEqual(b"1", b"".join(testing.load_file(self.get_src())))

    def test_save_file_should_create_file_with_list(self) -> None:
        testing = self.get_testing()
        testing.save_file(self.get_src(), b"1")
        testing.commit()
        self.assertEqual(b"1", b"".join(testing.load_file(self.get_src())))

    def test_save_file_should_create_file_with_text(self) -> None:
        testing = self.get_testing()
        testing.save_file(self.get_src(), "👩🏻")
        testing.commit()
        expected = "👩🏻".encode("utf8")
        self.assertEqual(expected, b"".join(testing.load_file(self.get_src())))

    def test_save_file_should_fail_if_src_is_folder(self) -> None:
        testing = self.get_testing()
        testing.create_folder(self.get_src())
        testing.commit()
        testing.save_file(self.get_src(), b"")
        with self.assertRaises(IsADirectoryError):
            testing.commit()

    def test_save_file_should_fail_if_tmp_exists(self) -> None:
        testing = self.get_testing()
        testing.create_file(self.get_root().append("src.tmp"), b"")
        testing.commit()
        testing.save_file(self.get_src(), b"")
        with self.assertRaises(FileExistsError):
            testing.commit()

    def test_save_file_should_fail_if_tmp_folder(self) -> None:
        testing = self.get_testing()
        testing.create_folder(self.get_root().append("src.tmp"))
        testing.commit()
        testing.save_file(self.get_src(), b"")
        with self.assertRaises(FileExistsError):
            testing.commit()

    def test_save_file_should_replace_file_with_bytes(self) -> None:
        testing = self.get_testing()
        testing.create_file(self.get_src(), b"1")
        testing.commit()
        testing.save_file(self.get_src(), b"2")
        testing.commit()
        self.assertEqual(b"2", b"".join(testing.load_file(self.get_src())))

    def test_save_file_should_replace_file_with_list(self) -> None:
        testing = self.get_testing()
        testing.create_file(self.get_src(), b"1")
        testing.commit()
        testing.save_file(self.get_src(), [b"2", "3"])
        testing.commit()
        self.assertEqual(b"23", b"".join(testing.load_file(self.get_src())))

    def test_save_file_should_replace_file_with_text(self) -> None:
        testing = self.get_testing()
        testing.create_file(self.get_src(), b"1")
        testing.commit()
        testing.save_file(self.get_src(), "👩🏻")
        testing.commit()
        expected = "👩🏻".encode("utf8")
        self.assertEqual(expected, b"".join(testing.load_file(self.get_src())))

    def test_scan_archive_should_fail_if_folder(self) -> None:
        testing = self.get_testing()
        testing.create_folder(self.get_src())
        testing.commit()
        with self.assertRaises(IsADirectoryError):
            testing.scan_archive(self.get_src())

    def test_scan_archive_should_fail_if_missing(self) -> None:
        testing = self.get_testing()
        with self.assertRaises(FileNotFoundError):
            testing.scan_archive(self.get_src())

    def test_scan_archive_should_fail_if_not_committed(self) -> None:
        testing = self.get_testing()
        testing.create_file(self.get_src(), "1")
        with self.assertRaises(RuntimeError):
            testing.scan_archive(self.get_src())

    def test_scan_archive_should_scan_archive(self) -> None:
        testing = self.get_testing()
        x = self.get_root().append("x")
        y = self.get_root().append("y")
        testing.create_file(x, b"a")
        testing.create_file(y, b"")
        testing.create_archive(
            self.get_arc(),
            {
                _path("a.txt"): x,
                _path("a/A.txt"): x,
                _path("a/aa/aaa.txt"): y,
            },
        )
        testing.delete_file(x)
        testing.delete_file(y)
        testing.commit()
        self.assertScanFolder(
            {
                "a": None,
                "a.txt": b"a",
                "a/A.txt": b"a",
                "a/aa": None,
                "a/aa/aaa.txt": b"",
            },
            testing.scan_archive(self.get_arc()),
        )

    def test_scan_file_should_fail_if_folder(self) -> None:
        testing = self.get_testing()
        testing.create_folder(self.get_src())
        testing.commit()
        with self.assertRaises(IsADirectoryError):
            testing.scan_file(self.get_src())

    def test_scan_file_should_fail_if_missing(self) -> None:
        testing = self.get_testing()
        with self.assertRaises(FileNotFoundError):
            testing.scan_file(self.get_src())

    def test_scan_file_should_fail_if_not_committed(self) -> None:
        testing = self.get_testing()
        testing.create_file(self.get_src(), "")
        with self.assertRaises(RuntimeError):
            testing.scan_file(self.get_src())

    def test_scan_file_should_fail_if_parent_file(self) -> None:
        testing = self.get_testing()
        testing.create_file(self.get_src(), "")
        testing.commit()
        with self.assertRaises(NotADirectoryError):
            testing.scan_file(self.get_src(_A.FILE))

    def test_scan_file_should_fail_if_parent_missing(self) -> None:
        testing = self.get_testing()
        with self.assertRaises(FileNotFoundError):
            testing.scan_file(self.get_src(_A.FILE))

    def test_scan_file_should_return_file(self) -> None:
        testing = self.get_testing()
        testing.create_file(self.get_src(), "1")
        testing.commit()
        result = testing.scan_file(self.get_src())
        self.assertEqual(0x83DCEFB7, result.crc)
        self.assertEqual(1, result.size)

    def test_scan_folder_should_fail_if_file(self) -> None:
        testing = self.get_testing()
        testing.create_file(self.get_src(), "1")
        testing.commit()
        with self.assertRaises(NotADirectoryError):
            testing.scan_folder(self.get_src())

    def test_scan_folder_should_fail_if_missing(self) -> None:
        testing = self.get_testing()
        with self.assertRaises(FileNotFoundError):
            testing.scan_folder(self.get_src())

    def test_scan_folder_should_fail_if_not_committed(self) -> None:
        testing = self.get_testing()
        testing.create_folder(self.get_src())
        with self.assertRaises(RuntimeError):
            testing.scan_folder(self.get_src())

    def test_scan_folder_should_return_result(self) -> None:
        testing = self.get_testing()
        testing.create_file(self.get_root().append("a"), "1")
        testing.create_folder(self.get_root().append("A"))
        testing.create_folder(self.get_root().append("b"))
        testing.create_folder(self.get_root().append("C"))
        testing.create_folder(self.get_root().append("c"))
        testing.create_file(self.get_root().append("c/ca"), "2")
        testing.create_folder(self.get_root().append("c/cB"))
        testing.create_folder(self.get_root().append("c/cb"))
        testing.commit()
        self.assertScanFolder(
            {
                "A": None,
                "C": None,
                "a": b"1",
                "b": None,
                "c": None,
                "c/cB": None,
                "c/ca": b"2",
                "c/cb": None,
            },
            testing.scan_folder(self.get_root()),
        )


class FileTest(TestCase):
    def test_clone_should_return_different_instance_each_time(self) -> None:
        first = _file()
        second = first.clone()
        third = first.clone()
        self.assertIsNot(first, second)
        self.assertIsNot(first, third)
        self.assertIsNot(second, third)

    def test_clone_should_return_same_structure(self) -> None:
        first = _file(1, 2, 3)
        self.assertEqual(_file_data(first), _file_data(first.clone()))

    def test_crc_should_return_value_passed_to_constructor(self) -> None:
        self.assertEqual(1, _file_data(_file(1)))

    def test_hash(self) -> None:
        test_list = [
            ("all zero", 0, 0, 0, 0),
            ("time not included if all zero", 0, 0, 1, 0),
            ("only size", 0, 1, 0, 0x100000000),
            ("time not included if only size", 0, 1, 1, 0x100000000),
            ("only crc", 1, 0, 0, 1),
            ("time not included if only crc", 1, 0, 1, 1),
            ("all one", 1, 1, 0, 0x100000001),
            ("time not included if all one", 1, 1, 1, 0x100000001),
        ]

        for test in test_list:
            with self.subTest(test[0]):
                testing = _file(test[1], test[2], test[3])
                self.assertEqual(test[4], testing.hash)

    def test_init(self) -> None:
        with self.subTest("should set zero crc by default"):
            self.assertEqual(0, File().crc)

        with self.subTest("should set zero size by default"):
            self.assertEqual(0, File().size)

        with self.subTest("should set zero time by default"):
            self.assertEqual(0, File().time)

    def test_repr_should_return_correct_value(self) -> None:
        testing = _file(1, 2, 3)
        self.assertEqual("File[%u, 1, 2, 3]" % id(testing), repr(testing))

    def test_size_should_return_value_passed_to_constructor(self) -> None:
        self.assertEqual(1, _file(size=1).size)

    def test_time_should_return_value_passed_to_constructor(self) -> None:
        self.assertEqual(1, _file(time=1).time)


class FolderDataTest(TestCase):
    def test_add_file(self) -> None:
        for success in [
            (
                "should create parent",
                {"other": b"a"},
                "parent/file",
                "other",
            ),
            (
                "should add to parent",
                {"parent": {"other": b"b"}},
                "parent/file",
                "parent/other",
            ),
            (
                "should add to root",
                {"other": b"a"},
                "file",
                "other",
            ),
        ]:
            with self.subTest(success[0]):
                expected = _file()
                testing = _folder_da(success[1])
                testing.add_file(_path(success[2]), expected)
                searcher = Folder.create_from_folder_data(testing)
                file = searcher.search(_path(success[2])).single.file
                other = searcher.search(_path(success[3])).single.file
                self.assertIs(expected, file)
                self.assertEqual(1, other.size)

        for fail in [
            (
                "should fail if already exists folder",
                {"folder": {}},
                "folder",
                FileExistsError,
            ),
            (
                "should fail if already exists file",
                {"file": b""},
                "file",
                FileExistsError,
            ),
            (
                "should fail if already exists child folder",
                {"parent": {"folder": {}}},
                "parent/folder",
                FileExistsError,
            ),
            (
                "should fail if already exists child file",
                {"parent": {"file": b""}},
                "parent/file",
                FileExistsError,
            ),
            (
                "should fail if parent is file",
                {"parent": b""},
                "parent/file",
                NotADirectoryError,
            ),
        ]:
            with self.subTest(fail[0]):
                testing = _folder_da(fail[1])
                with self.assertRaises(fail[3]):
                    testing.add_file(_path(fail[2]), _file())


class FolderSearchItemTest(TestCase):
    def test_file_path_should_fail_if_folder(self) -> None:
        testing = _folder_search_item(folder=dict(), path="path")
        with self.assertRaises(IsADirectoryError):
            _ = testing.file_path

    def test_file_path_should_return_path_if_file(self) -> None:
        testing = _folder_search_item(file=1, path="path")
        self.assertEqual("path", str(testing.file_path))

    def test_file_should_fail_if_none(self) -> None:
        testing = _folder_search_item(folder=dict())
        with self.assertRaises(IsADirectoryError):
            _ = testing.file

    def test_file_should_return_passed(self) -> None:
        result = _folder_search_item(file=1).file
        self.assertEqual(1, _file_data(result))

    def test_folder_path_should_fail_if_file(self) -> None:
        testing = _folder_search_item(file=1, path="path")
        with self.assertRaises(NotADirectoryError):
            _ = testing.folder_path

    def test_folder_path_should_return_path_if_folder(self) -> None:
        testing = _folder_search_item(folder=dict(), path="path")
        self.assertEqual("path", str(testing.folder_path))

    def test_folder_should_fail_if_none(self) -> None:
        testing = _folder_search_item(file=1)
        with self.assertRaises(NotADirectoryError):
            _ = testing.folder

    def test_folder_should_return_passed(self) -> None:
        result = _folder_search_item(folder={"a": 1}).folder
        self.assertEqual({"a": 1}, _folder_data(result))

    def test_init(self) -> None:
        for fail in [
            (None, None),
            (1, dict()),
        ]:
            with self.subTest(fail):
                with self.assertRaises(RuntimeError):
                    _folder_search_item(
                        file=fail[0],
                        folder=fail[1],
                    )

    def test_path_should_return_passed(self) -> None:
        result = _folder_search_item(file=1, path="x").path
        self.assertEqual("x", str(result))

    def test_tag_should_return_passed(self) -> None:
        result = _folder_search_item(file=1, tag="x").tag
        self.assertEqual("x", result)


class FolderSearchResultTest(TestCase):
    def test_any(self) -> None:
        with self.subTest("should return any"):
            testing = _folder_search_result([("a", 1)], [("b", dict())])
            result = str(testing.any.path)
            self.assertTrue((result == "a") or (result == "b"))
        with self.subTest("should fail if nothing found"):
            testing = _folder_search_result()
            with self.assertRaises(FileNotFoundError):
                _ = testing.any

    def test_any_should_be_cached(self) -> None:
        testing = _folder_search_result([("a", 1)])
        first = testing.any
        second = testing.any
        self.assertIs(first, second)

    def test_files(self) -> None:
        for success in [
            ([("a/b", 1)], {"a/b": 1}),
        ]:
            with self.subTest(success):
                testing = _folder_search_result(success[0])
                result = testing.files
                actual = dict(
                    map(
                        lambda x: (
                            str(x[0]),
                            _file_data(x[1]),
                        ),
                        result.items(),
                    )
                )
                self.assertEqual(success[1], actual)

    def test_folders(self) -> None:
        for success in [
            ([("a/b", {"c": 1})], {"a/b": {"c": 1}}),
        ]:
            with self.subTest(success):
                testing = _folder_search_result(folders=success[0])
                result = testing.folders
                actual = dict(
                    map(
                        lambda x: (
                            str(x[0]),
                            _folder_data(x[1]),
                        ),
                        result.items(),
                    )
                )
                self.assertEqual(success[1], actual)

    def test_init(self) -> None:
        for fail in [
            ([("a", 1), ("a", 2)], None),
            (None, [("a", {"a": 1}), ("a", {"a": 2})]),
            ([("a", 1)], [("a", {"a": 1})]),
        ]:
            with self.subTest(fail):
                with self.assertRaises(RuntimeError):
                    _folder_search_result(
                        files=fail[0],
                        folders=fail[1],
                    )

    def test_paths(self) -> None:
        for success in [
            (
                [("a", 1)],
                [("b", dict())],
                {"a", "b"},
            ),
        ]:
            with self.subTest(success):
                testing = _folder_search_result(success[0], success[1])
                result = testing.paths
                actual = set(map(str, result))
                self.assertEqual(success[2], actual)

    def test_paths_should_be_cached(self) -> None:
        testing = _folder_search_result(list(), list())
        first = testing.paths
        second = testing.paths
        self.assertIs(first, second)

    def test_single(self) -> None:
        for success in [
            ([("a", 1)], [], ("a", 1, "")),
            ([], [("a", dict())], ("a", dict(), "")),
        ]:
            with self.subTest(success):
                testing = _folder_search_result(success[0], success[1])
                result = testing.single
                actual = _folder_search_item_data(result)
                self.assertEqual(success[2], actual)
        for fail in [
            ([], [], FileNotFoundError),
            ([("a", 1), ("b", 2)], [], FileExistsError),
            ([], [("a", dict()), ("b", dict())], FileExistsError),
            ([("a", 1)], [("b", dict())], FileExistsError),
        ]:
            with self.subTest(fail):
                testing = _folder_search_result(fail[0], fail[1])
                with self.assertRaises(fail[2]):
                    _ = testing.single

    def test_single_should_be_cached(self) -> None:
        testing = _folder_search_result([("a", 1)], list())
        first = testing.single
        second = testing.single
        self.assertIs(first, second)


class FolderTest(TestCase):
    def test_hash(self) -> None:
        for test in [
            (dict(), 0),
            (
                {
                    "a": 1,
                    "b": {
                        "c": 2,
                    },
                },
                0xE8B7BE43 + 1 + 0x71BEEFF9 + 0x6B9DF6F + 2,
            ),
        ]:
            with self.subTest():
                self.assertEqual(test[1], _folder(test[0]).hash())

    def test_index(self) -> None:
        with self.subTest("should return all"):
            testing = _folder(
                {
                    "A": b"1",
                    "B": {},
                    "C": {},
                    "a": b"22",
                    "b": {
                        "A": b"333",
                        "B": {},
                        "C": {},
                        "a": b"4444",
                        "b": {},
                        "c": b"55555",
                    },
                    "c": b"666666",
                }
            )
            result = testing.index
            self.assertEqual(
                _simplify(
                    {
                        "A": 1,
                        "a": 2,
                        "b/A": 3,
                        "b/a": 4,
                        "b/c": 5,
                        "c": 6,
                    }
                ),
                _simplify(result.files),
            )
            self.assertEqual(
                _simplify(
                    {
                        "B": {},
                        "C": {},
                        "b": {
                            "A": 3,
                            "B": {},
                            "C": {},
                            "a": 4,
                            "b": {},
                            "c": 5,
                        },
                        "b/B": {},
                        "b/C": {},
                        "b/b": {},
                    }
                ),
                _simplify(result.folders),
            )
            self.assertEqual(
                _simplify(
                    {
                        "A",
                        "B",
                        "C",
                        "a",
                        "b",
                        "b/A",
                        "b/B",
                        "b/C",
                        "b/a",
                        "b/b",
                        "b/c",
                        "c",
                    }
                ),
                _simplify(result.paths),
            )

        with self.subTest("should return cached empty"):
            testing = _folder()
            cached = testing.index
            self.assertIs(cached, testing.index)

        with self.subTest("should return cached full"):
            testing = _folder({"a": {}})
            cached = testing.index
            self.assertIs(cached, testing.index)

        with self.subTest("should return empty"):
            testing = _folder()
            result = testing.index
            self.assertEqual(dict(), _simplify(result.files))
            self.assertEqual(dict(), _simplify(result.folders))
            self.assertEqual(set(), _simplify(result.paths))

    def test_is_empty(self) -> None:
        for success in [
            ("empty if no files and folders", {}, True),
            ("not empty if has files", {"a": b""}, False),
            ("not empty if has folders", {"b": {}}, False),
            ("not empty if has files and folders", {"a": b"", "b": {}}, False),
        ]:
            with self.subTest("should be %s" % success[0]):
                testing = _folder(data=success[1])
                self.assertEqual(success[2], testing.is_empty)

    def test_lower(self):
        for test in [
            (dict(), dict()),
            (
                {
                    "a": 0,
                    "A": 0,
                    "b": 0,
                    "B": dict(),
                    "c": dict(),
                    "C": dict(),
                    "d": {
                        "da": 0,
                        "db": dict(),
                    },
                },
                {
                    "a": {"a", "A"},
                    "b": {"b", "B"},
                    "c": {"c", "C"},
                    "d": {"d"},
                },
            ),
        ]:
            with self.subTest():
                result = _folder(test[0]).lower()
                items = result.items()
                actual = {str(i[0]): set(map(str, i[1])) for i in items}
                self.assertEqual(test[1], actual)

    def test_search(self) -> None:
        folder = _folder(
            {
                "A": 1,
                "a": 2,
                "B": {
                    "BA": 31,
                    "Ba": 32,
                    "BB": {
                        "BBA": 331,
                        "BBa": 332,
                    },
                    "Bb": {
                        "BbA": 341,
                        "Bba": 342,
                    },
                },
                "b": {
                    "bA": 41,
                    "ba": 42,
                    "bB": {
                        "bBA": 431,
                        "bBa": 432,
                    },
                    "bb": {
                        "bbA": 441,
                        "bba": 442,
                    },
                },
                "C": {
                    "bA": 51,
                    "ba": 52,
                    "bB": {
                        "bBA": 531,
                        "bBa": 532,
                    },
                    "bb": {
                        "bbA": 541,
                        "bba": 542,
                    },
                },
            }
        )
        for success in [
            ("A", {"A", "a"}, None, None, False),
            ("a", {"A", "a"}, None, None, False),
            ("B", {"B", "b"}, None, None, False),
            ("b", {"B", "b"}, None, None, False),
            ("ba", set[str](), None, None, False),
            ("*/a", set[str](), None, None, False),
            ("a/*", set[str](), None, None, False),
            ("*/a/*", set[str](), None, None, False),
            ("*/b", set[str](), None, None, False),
            (
                "b/*",
                {
                    "B/BA",
                    "B/Ba",
                    "B/BB",
                    "B/Bb",
                    "b/bA",
                    "b/ba",
                    "b/bB",
                    "b/bb",
                },
                None,
                None,
                False,
            ),
            ("*/b/*", set[str](), None, None, False),
            ("**/a", {"A", "a"}, None, None, False),
            ("a/**", {"A", "a"}, None, None, False),
            ("**/b", {"B", "b"}, None, None, False),
            (
                "b/**",
                {
                    "B",
                    "B/BA",
                    "B/Ba",
                    "B/BB",
                    "B/BB/BBA",
                    "B/BB/BBa",
                    "B/Bb",
                    "B/Bb/BbA",
                    "B/Bb/Bba",
                    "b",
                    "b/bA",
                    "b/ba",
                    "b/bB",
                    "b/bB/bBA",
                    "b/bB/bBa",
                    "b/bb",
                    "b/bb/bbA",
                    "b/bb/bba",
                },
                None,
                None,
                False,
            ),
            (
                "**/b/**",
                {
                    "B",
                    "B/BA",
                    "B/Ba",
                    "B/BB",
                    "B/BB/BBA",
                    "B/BB/BBa",
                    "B/Bb",
                    "B/Bb/BbA",
                    "B/Bb/Bba",
                    "b",
                    "b/bA",
                    "b/ba",
                    "b/bB",
                    "b/bB/bBA",
                    "b/bB/bBa",
                    "b/bb",
                    "b/bb/bbA",
                    "b/bb/bba",
                },
                None,
                None,
                False,
            ),
            (
                "*/ba",
                {
                    "B/BA",
                    "B/Ba",
                    "b/bA",
                    "b/ba",
                    "C/bA",
                    "C/ba",
                },
                None,
                None,
                False,
            ),
            ("ba/*", set(), None, None, False),
            ("*/ba/*", set(), None, None, False),
            (
                "**/*a",
                {
                    "A",
                    "a",
                    "B/BA",
                    "B/Ba",
                    "B/BB/BBA",
                    "B/BB/BBa",
                    "B/Bb/BbA",
                    "B/Bb/Bba",
                    "b/bA",
                    "b/ba",
                    "b/bB/bBA",
                    "b/bB/bBa",
                    "b/bb/bbA",
                    "b/bb/bba",
                    "C/bA",
                    "C/ba",
                    "C/bB/bBA",
                    "C/bB/bBa",
                    "C/bb/bbA",
                    "C/bb/bba",
                },
                None,
                None,
                False,
            ),
            ("**/a*", {"A", "a"}, None, None, False),
            (
                "**/b*",
                {
                    "B",
                    "B/BA",
                    "B/Ba",
                    "B/BB",
                    "B/BB/BBA",
                    "B/BB/BBa",
                    "B/Bb",
                    "B/Bb/BbA",
                    "B/Bb/Bba",
                    "b",
                    "b/bA",
                    "b/ba",
                    "b/bB",
                    "b/bB/bBA",
                    "b/bB/bBa",
                    "b/bb",
                    "b/bb/bbA",
                    "b/bb/bba",
                    "C/bA",
                    "C/ba",
                    "C/bB",
                    "C/bB/bBA",
                    "C/bB/bBa",
                    "C/bb",
                    "C/bb/bbA",
                    "C/bb/bba",
                },
                None,
                None,
                False,
            ),
            (
                "**/*b*",
                {
                    "B",
                    "B/BA",
                    "B/Ba",
                    "B/BB",
                    "B/BB/BBA",
                    "B/BB/BBa",
                    "B/Bb",
                    "B/Bb/BbA",
                    "B/Bb/Bba",
                    "b",
                    "b/bA",
                    "b/ba",
                    "b/bB",
                    "b/bB/bBA",
                    "b/bB/bBa",
                    "b/bb",
                    "b/bb/bbA",
                    "b/bb/bba",
                    "C/bA",
                    "C/ba",
                    "C/bB",
                    "C/bB/bBA",
                    "C/bB/bBa",
                    "C/bb",
                    "C/bb/bbA",
                    "C/bb/bba",
                },
                None,
                None,
                False,
            ),
            (
                "*",
                {
                    "A",
                    "a",
                    "B",
                    "b",
                    "C",
                },
                None,
                None,
                False,
            ),
            ("*", set[str](), False, False, False),
            (
                "*",
                {
                    "A",
                    "a",
                },
                True,
                None,
                False,
            ),
            (
                "*",
                {
                    "B",
                    "b",
                    "C",
                },
                None,
                True,
                False,
            ),
            (
                "**",
                {
                    "A",
                    "a",
                    "B",
                    "B/BA",
                    "B/Ba",
                    "B/BB",
                    "B/BB/BBA",
                    "B/BB/BBa",
                    "B/Bb",
                    "B/Bb/BbA",
                    "B/Bb/Bba",
                    "b",
                    "b/bA",
                    "b/ba",
                    "b/bB",
                    "b/bB/bBA",
                    "b/bB/bBa",
                    "b/bb",
                    "b/bb/bbA",
                    "b/bb/bba",
                    "C",
                    "C/bA",
                    "C/ba",
                    "C/bB",
                    "C/bB/bBA",
                    "C/bB/bBa",
                    "C/bb",
                    "C/bb/bbA",
                    "C/bb/bba",
                },
                None,
                None,
                False,
            ),
            ("**", set[str](), False, False, False),
            (
                "**",
                {
                    "A",
                    "a",
                    "B/BA",
                    "B/Ba",
                    "B/BB/BBA",
                    "B/BB/BBa",
                    "B/Bb/BbA",
                    "B/Bb/Bba",
                    "b/bA",
                    "b/ba",
                    "b/bB/bBA",
                    "b/bB/bBa",
                    "b/bb/bbA",
                    "b/bb/bba",
                    "C/bA",
                    "C/ba",
                    "C/bB/bBA",
                    "C/bB/bBa",
                    "C/bb/bbA",
                    "C/bb/bba",
                },
                True,
                None,
                False,
            ),
            (
                "**",
                {
                    "B",
                    "B/BB",
                    "B/Bb",
                    "b",
                    "b/bB",
                    "b/bb",
                    "C",
                    "C/bB",
                    "C/bb",
                },
                None,
                True,
                False,
            ),
            ("a", {"A", "a"}, True, None, False),
            ("a", set[str](), None, True, False),
            ("b", set[str](), True, None, False),
            ("b", {"B", "b"}, None, True, False),
            ("c", set[str](), None, None, True),
            (
                "*/*a",
                {
                    "B/BA",
                    "B/Ba",
                    "C/bA",
                    "C/ba",
                    "b/bA",
                    "b/ba",
                },
                None,
                None,
                False,
            ),
            (
                ("*/*a",),
                {
                    "B/BA",
                    "B/Ba",
                    "C/bA",
                    "C/ba",
                    "b/bA",
                    "b/ba",
                },
                None,
                None,
                False,
            ),
            (
                ("*", "*a"),
                {
                    "B/BA",
                    "B/Ba",
                    "C/bA",
                    "C/ba",
                    "b/bA",
                    "b/ba",
                },
                None,
                None,
                False,
            ),
            (_path("*/*a"), set[str](), None, None, False),
            (("*", _path("*a")), set[str](), None, None, False),
            (_path("B/*a"), set[str](), None, None, False),
            (
                _path("b/ba"),
                {
                    "b/ba",
                    "b/bA",
                    "B/Ba",
                    "B/BA",
                },
                None,
                None,
                False,
            ),
            ("?/*B", {"B", "B/BB", "b/bB", "C/bB"}, None, None, True),
        ]:
            with self.subTest(success):
                result = folder.search(
                    success[0],
                    files=success[2],
                    folders=success[3],
                    sensitive=success[4],
                ).paths
                actual = set(map(str, result))
                self.assertEqual(success[1], actual)
        for fail in [
            ("", RuntimeError),
            ("*/", RuntimeError),
            ("/*", RuntimeError),
            ("**/", RuntimeError),
            ("/**", RuntimeError),
            ("a/", RuntimeError),
            ("/a", RuntimeError),
            (_path(""), RuntimeError),
        ]:
            with self.subTest(fail):
                with self.assertRaises(fail[1]):
                    folder.search(fail[0])


class MemoryFilesystemTest(FilesystemProtocolTest):
    def get_archive_extension(self) -> str:
        return ".json"

    def get_path(self, path: str) -> VirtualPath:
        return self.get_root().append(path)

    def get_root(self) -> VirtualPath:
        return self.path

    def get_testing(self) -> FilesystemProtocol:
        return self.testing

    def setUp(self) -> None:
        super().setUp()
        self.path = VirtualPath()
        self.testing = MemoryFilesystem()

    def test_create_archive_should_create_json(self) -> None:
        testing = self.get_testing()
        testing.create_file(self.get_path("a.txt"), b"1")
        testing.create_folder(self.get_path("b"))
        testing.create_file(self.get_path("b/aa.txt"), b"2")
        testing.create_folder(self.get_path("b/bb"))
        testing.create_file(self.get_path("b/bb/aaa.txt"), b"3")
        testing.create_archive(
            self.get_arc(),
            {
                _path("a.txt"): self.get_path("a.txt"),
                _path("b/aa.txt"): self.get_path("b/aa.txt"),
                _path("b/bb/aaa.txt"): self.get_path("b/bb/aaa.txt"),
            },
        )
        testing.commit()
        expected = (
            b"{\n"
            b'\t"a.txt": "MQ==\\n",\n'
            b'\t"b": {\n'
            b'\t\t"aa.txt": "Mg==\\n",\n'
            b'\t\t"bb": {\n'
            b'\t\t\t"aaa.txt": "Mw==\\n"\n'
            b"\t\t}\n"
            b"\t}\n"
            b"}"
        )
        self.assertEqual(expected, b"".join(testing.load_file(self.get_arc())))

    def test_scan_archive_should_fail_if_not_a_json(self) -> None:
        testing = self.get_testing()
        testing.create_file(self.get_arc(), b"")
        testing.commit()
        with self.assertRaises(Exception):
            testing.scan_archive(self.get_arc())

    def test_scan_archive_should_fail_if_not_an_object(self) -> None:
        testing = self.get_testing()
        testing.create_file(self.get_arc(), b"[]")
        testing.commit()
        with self.assertRaises(RuntimeError):
            testing.scan_archive(self.get_arc())


class RealFilesystemTest(FilesystemProtocolTest):
    def assertTempFolder(self, expected: dict[str, bytes | None]) -> None:
        actual = self.get_testing().scan_folder(self.path)

        tmp = _path("tmp")

        self.assertFalse(tmp in actual.files)

        self.assertScanFolder(expected, actual.folders[tmp])

    def create_filesystem(self, src: bool = False) -> RealFilesystem:
        return RealFilesystem(self.src if src else self.tmp)

    def get_archive_extension(self) -> str:
        return ".7z"

    def get_root(self) -> VirtualPath:
        return self.top

    def get_testing(self) -> FilesystemProtocol:
        return self.testing

    def setUp(self) -> None:
        super().setUp()
        self.root = TemporaryDirectory()
        self.path = _path(self.root.name)
        self.top = self.path.append("top")
        self.tmp = self.path.append("tmp")
        self.testing = self.create_filesystem()
        self.src = self.get_src()
        self.dst = self.get_dst()
        self.testing.create_folder(self.top)
        self.testing.commit()

    def tearDown(self) -> None:
        self.root.cleanup()
        super().tearDown()

    def test_commit_should_execute_all_actions(self) -> None:
        self.testing.create_file(self.src, "1")
        self.testing.move_file(self.src, self.dst)
        self.testing.delete_file(self.dst)
        self.testing.create_folder(self.src)
        self.testing.move_folder(self.src, self.dst)
        self.testing.delete_folder(self.dst)
        self.testing.commit()
        self.assertFolder(dict())
        self.assertTempFolder(dict())

    def test_commit_should_not_fail_next_time_after_deletion(self) -> None:
        self.testing.create_file(self.src, b"")
        self.testing.delete_file(self.src)
        self.testing.commit()
        self.testing.commit()
        self.assertFolder(dict())
        self.assertTempFolder(dict())

    def test_construct_should_fail_if_cache_is_folder(self) -> None:
        cache_path = self.src.join(self.testing._get_crc_cache_name())
        self.testing.create_folder(cache_path.branch)
        self.testing.create_folder(cache_path)
        self.testing.commit()
        with self.assertRaises(IsADirectoryError):
            self.create_filesystem(True)

    def test_construct_should_fail_if_cache_size_is_wrong(self) -> None:
        cache_path = self.src.join(self.testing._get_crc_cache_name())
        self.testing.create_folder(cache_path.branch)
        self.testing.create_file(cache_path, b"1")
        self.testing.commit()
        with self.assertRaises(Exception):
            self.create_filesystem(True)

    def test_construct_should_fail_if_temporary_is_file(self) -> None:
        self.testing.create_file(self.src, b"")
        self.testing.commit()
        with self.assertRaises(NotADirectoryError):
            self.create_filesystem(True)

    def test_construct_should_not_fail_if_cache_not_exists(self) -> None:
        self.testing.create_folder(self.src)
        self.testing.commit()
        self.assertIsInstance(self.create_filesystem(True), RealFilesystem)

    def test_construct_should_not_fail_if_temporary_not_exists(self) -> None:
        self.assertIsInstance(self.create_filesystem(True), RealFilesystem)

    def test_construct_should_read_empty_cache(self) -> None:
        cache_path = self.src.join(self.testing._get_crc_cache_name())
        self.testing.create_folder(cache_path.branch)
        self.testing.create_file(cache_path, b"")
        self.testing.commit()
        self.assertIsInstance(self.create_filesystem(True), RealFilesystem)

    def test_create_archive_should_create_rar(self) -> None:
        arc = self.get_root().append("arc.rar")
        testing = self.get_testing()
        testing.create_file(self.get_src(), b"1")
        testing.create_archive(
            arc,
            {
                self.get_src().leaf.append("a"): self.get_src(),
            },
        )
        testing.commit()
        self.assertScanFolder(
            {
                "src": None,
                "src/a": b"1",
            },
            testing.scan_archive(arc),
        )

    def test_create_file_should_can_rollback(self) -> None:
        super().test_create_file_should_can_rollback()
        self.assertTempFolder(dict())

    def test_create_folder_should_can_rollback(self) -> None:
        super().test_create_folder_should_can_rollback()
        self.assertTempFolder(dict())

    def test_delete_fild_should_delete_file(self) -> None:
        super().test_delete_fild_should_delete_file()
        self.assertTempFolder(dict())

    def test_delete_file_should_can_rollback(self) -> None:
        super().test_delete_file_should_can_rollback()
        self.assertTempFolder(dict())

    def test_delete_file_should_can_rollback_skipped(self) -> None:
        super().test_delete_file_should_can_rollback_skipped()
        self.assertTempFolder(dict())

    def test_extract_archive_should_extract_7zip(self) -> None:
        path = self.top.append("a.7z")
        # noinspection SpellCheckingInspection
        archive = decodebytes(
            b"N3q8ryccAASf6UZ8hwAAAAAAAAAiAAAAAAAAAHg9RFUBAAFhYQ"
            b"AAAIEzB64P2rHI9cJHeTuquUIETVslntxF05Ve33DJ1S9o3f4u"
            b"Qrn9GDRpjuIwAtDEABAjDzxNrZVShqfEaVTMBBgTJdduIUri2J"
            b"f3oAtmvCd2jTniBKuGxngSxPqD/2XZHnoqZs6fDU6LQqShU/Er"
            b"pGOFIxKlsu7shCDP2zOgAAAXBgYBCYCBAAcLAQABIwMBAQVdAB"
            b"AAAAyA4goBI72srgAA"
        )
        self.testing.create_file(path, archive)
        self.testing.create_folder(self.dst)
        self.testing.extract_archive(
            path,
            {
                _path("a.txt"): self.dst.append("f1"),
                _path("a/A.txt"): self.dst.append("f2"),
                _path("a/aa/aaa.txt"): self.dst.append("f3"),
            },
        )
        self.testing.commit()
        self.assertFolder(
            {
                "a.7z": archive,
                "dst": None,
                "dst/f1": b"a",
                "dst/f2": b"a",
                "dst/f3": b"",
            }
        )
        self.assertTempFolder(dict())

    def test_extract_archive_should_extract_rar(self) -> None:
        path = self.top.append("a.rar")
        # noinspection SpellCheckingInspection
        archive = decodebytes(
            b"UmFyIRoHAQDz4YLrCwEFBwAGAQGAgIAASRbERh0CAoEABoEAtI"
            b"MCENYYZEO+t+iAAAEHYS9BLnR4dGEu9JvKIgICgAAGgAC0gwLG"
            b"TxlkAAAAAIAAAQxhL2FhL2FhYS50eHQfi6fCGwICgQAGgQC0gw"
            b"IO1hhkQ7636IAAAQVhLnR4dGF46K89GAICAAcA/YMBgmkZZAAA"
            b"AACAAAEEYS9hYtPp1vQYAgIABwD9gwHGTxlkAAAAAIAAAQRhL2"
            b"FhXzSnJhUCAgAHAP2DAYJpGWQAAAAAgAABAWFJjcEWFQICAAcA"
            b"/YMB1GkZZAAAAACAAAEBYh13VlEDBQQA"
        )
        self.testing.create_file(path, archive)
        self.testing.create_folder(self.dst)
        self.testing.extract_archive(
            path,
            {
                _path("a.txt"): self.dst.append("f1"),
                _path("a/A.txt"): self.dst.append("f2"),
                _path("a/aa/aaa.txt"): self.dst.append("f3"),
            },
        )
        self.testing.commit()
        self.assertFolder(
            {
                "a.rar": archive,
                "dst": None,
                "dst/f1": b"a",
                "dst/f2": b"a",
                "dst/f3": b"",
            }
        )
        self.assertTempFolder(dict())

    def test_get_archive_cache_key(self) -> None:
        self.assertEqual(
            crc32(b"~1~2"),
            self.testing._get_archive_cache_key(1, 2),
        )

    def test_get_archive_cache_name(self) -> None:
        self.assertNotEqual("", str(self.testing._get_archive_cache_name()))

    def test_get_crc_cache_key(self) -> None:
        self.assertEqual(
            crc32(b"~1~2~a"),
            self.testing._get_crc_cache_key(_path("a"), 1, 2),
        )

    def test_get_crc_should_add_to_cache(self) -> None:
        self.testing.create_file(self.src, b"1")
        self.testing.commit()
        self.testing._get_crc(self.src, 1, 0)
        self.testing.delete_file(self.src)
        self.testing.commit()
        crc = self.testing._get_crc(self.src, 1, 0)
        self.assertEqual(0x83DCEFB7, crc)

    def test_get_crc_should_append_cache_file(self) -> None:
        temp = self.create_filesystem()
        temp.create_file(self.src, b"1")
        temp.commit()
        temp._get_crc(self.src, 1, 0)
        temp.delete_file(self.src)
        temp.commit()
        self.testing.create_file(self.dst, b"2")
        self.testing.commit()
        self.testing._get_crc(self.dst, 1, 0)
        self.testing.delete_file(self.dst)
        self.testing.commit()
        check = self.create_filesystem()
        self.assertEqual(0x1AD5BE0D, check._get_crc(self.dst, 1, 0))
        self.assertEqual(0x83DCEFB7, check._get_crc(self.src, 1, 0))

    def test_get_crc_should_calculate_crc_for_big_file(self) -> None:
        self.testing.create_file(self.src, b"\0" * 1_000_001)
        self.testing.commit()
        crc = self.testing._get_crc(self.src, 1_000_001, 0)
        self.assertEqual(0xC5A72805, crc)

    def test_get_crc_should_calculate_crc_for_empty_file(self) -> None:
        self.testing.create_file(self.src, b"")
        self.testing.commit()
        crc = self.testing._get_crc(self.src, 0, 0)
        self.assertEqual(0, crc)

    def test_get_crc_should_calculate_crc_for_normal_file(self) -> None:
        self.testing.create_file(self.src, b"1")
        self.testing.commit()
        crc = self.testing._get_crc(self.src, 1, 0)
        self.assertEqual(0x83DCEFB7, crc)

    def test_get_crc_should_create_cache_file(self) -> None:
        self.testing.create_file(self.dst, b"2")
        self.testing.commit()
        self.testing._get_crc(self.dst, 1, 0)
        self.testing.delete_file(self.dst)
        self.testing.commit()
        check = self.create_filesystem()
        self.assertEqual(0x1AD5BE0D, check._get_crc(self.dst, 1, 0))

    def test_get_crc_should_create_metadata_folder(self) -> None:
        self.testing.create_file(self.dst, b"2")
        self.testing.commit()
        self.testing._get_crc(self.dst, 1, 0)
        self.testing.delete_file(self.dst)
        self.testing.commit()
        result = self.testing.scan_folder(self.path)
        self.assertIn(self.tmp.leaf, result.folders)

    def test_get_crc_should_fail_if_cache_is_directory(self) -> None:
        cache_path = self.tmp.join(self.testing._get_crc_cache_name())
        self.testing.create_folder(cache_path.branch)
        self.testing.create_folder(cache_path)
        self.testing.create_file(self.src, b"")
        self.testing.commit()
        with self.assertRaises(IsADirectoryError):
            self.testing._get_crc(self.src, 0, 0)

    def test_get_crc_should_fail_if_meta_is_file(self) -> None:
        self.testing.create_file(self.tmp, b"")
        self.testing.create_file(self.src, b"")
        self.testing.commit()
        with self.assertRaises(NotADirectoryError):
            self.testing._get_crc(self.src, 0, 0)

    def test_get_crc_should_fail_if_not_exists(self) -> None:
        with self.assertRaises(FileNotFoundError):
            self.testing._get_crc(self.src, 0, 0)

    def test_get_crc_should_return_cached(self) -> None:
        cache_path = self.tmp.join(self.testing._get_crc_cache_name())
        self.testing.create_folder(cache_path.branch)
        self.testing.create_file(cache_path, pack("!QQ", 1606817539, 3))
        self.testing.commit()
        fs = self.create_filesystem()
        crc = fs._get_crc(_path("x"), 1, 2)
        self.assertEqual(3, crc)

    def test_get_temporary_next_should_return_first(self) -> None:
        self.assertIs(
            self.tmp.append("1/1"),
            self.testing._get_temporary_next(),
        )
        self.assertFolder(dict())
        self.assertTempFolder({"1": None})

    def test_get_temporary_next_should_return_second(self) -> None:
        self.testing._get_temporary_next()
        self.assertIs(
            self.tmp.append("1/2"),
            self.testing._get_temporary_next(),
        )
        self.assertFolder(dict())
        self.assertTempFolder({"1": None})

    def test_get_temporary_root_should_cache_result(self) -> None:
        self.assertIs(self.tmp.append("1"), self.testing._get_temporary_root())
        self.assertIs(self.tmp.append("1"), self.testing._get_temporary_root())

    def test_get_temporary_root_should_create_root(self) -> None:
        self.testing._get_temporary_root()
        self.assertFolder(dict())
        self.assertTempFolder({"1": None})

    def test_get_temporary_root_should_fail_if_full(self) -> None:
        self.testing.create_folder(self.tmp)
        self.testing.create_folder(self.tmp.append("1"))
        self.testing.create_folder(self.tmp.append("2"))
        self.testing.create_folder(self.tmp.append("3"))
        self.testing.create_folder(self.tmp.append("4"))
        self.testing.create_folder(self.tmp.append("5"))
        self.testing.create_folder(self.tmp.append("6"))
        self.testing.create_folder(self.tmp.append("7"))
        self.testing.create_folder(self.tmp.append("8"))
        self.testing.create_folder(self.tmp.append("9"))
        self.testing.commit()
        with self.assertRaises(RuntimeError):
            self.testing._get_temporary_root()
        self.assertFolder(dict())
        self.assertTempFolder(
            {
                "1": None,
                "2": None,
                "3": None,
                "4": None,
                "5": None,
                "6": None,
                "7": None,
                "8": None,
                "9": None,
            }
        )

    def test_get_temporary_root_should_get_first_namespace(self) -> None:
        self.testing.create_folder(self.tmp)
        self.testing.commit()
        self.assertIs(self.tmp.append("1"), self.testing._get_temporary_root())
        self.assertFolder(dict())
        self.assertTempFolder({"1": None})

    def test_get_temporary_root_should_get_last_namespace(self) -> None:
        self.testing.create_folder(self.tmp)
        self.testing.create_folder(self.tmp.append("1"))
        self.testing.create_folder(self.tmp.append("2"))
        self.testing.create_folder(self.tmp.append("3"))
        self.testing.create_folder(self.tmp.append("4"))
        self.testing.create_folder(self.tmp.append("5"))
        self.testing.create_folder(self.tmp.append("6"))
        self.testing.create_folder(self.tmp.append("7"))
        self.testing.create_folder(self.tmp.append("8"))
        self.testing.commit()
        self.assertIs(self.tmp.append("9"), self.testing._get_temporary_root())
        self.assertFolder(dict())
        self.assertTempFolder(
            {
                "1": None,
                "2": None,
                "3": None,
                "4": None,
                "5": None,
                "6": None,
                "7": None,
                "8": None,
                "9": None,
            }
        )

    def test_read_archive_cache_item(self) -> None:
        with self.subTest("should return cache item"):
            key = 1
            folder = _folder()
            result = self.testing._read_archive_cache_item((key, folder))
            self.assertEqual((key, folder), result)

        for fail in [
            ("should fail if wrong item type", "wrong"),
            ("should fail if empty", tuple()),
            ("should fail if wrong key", ("wrong", _folder())),
            ("should fail if no value", (1,)),
            ("should fail if wrong value", (1, "wrong")),
            ("should fail in more values", (1, _folder(), "wrong")),
        ]:
            with self.subTest(fail[0]):
                with self.assertRaises(RuntimeError):
                    self.testing._read_archive_cache_item(fail[1])

    def test_read_archive_cache_should_fail_if_wrong_data(self) -> None:
        cache_name = self.testing._get_archive_cache_name()
        cache_path = self.tmp.join(cache_name)
        self.testing.create_folder(self.tmp)
        self.testing.create_file(cache_path, dumps("wrong"))
        self.testing.commit()
        with self.assertRaises(RuntimeError):
            self.testing._read_archive_cache()

    def test_read_archive_cache_should_fail_if_wrong_format(self) -> None:
        cache_name = self.testing._get_archive_cache_name()
        cache_path = self.tmp.join(cache_name)
        self.testing.create_folder(self.tmp)
        self.testing.create_file(cache_path, b"wrong")
        self.testing.commit()
        with self.assertRaises(RuntimeError):
            self.testing._read_archive_cache()

    def test_read_archive_cache_should_return_cache(self) -> None:
        cache_name = self.testing._get_archive_cache_name()
        cache_path = self.tmp.join(cache_name)
        self.testing.create_folder(self.tmp)
        self.testing.create_file(
            cache_path,
            b"".join((dumps((1, _folder())), dumps((0, _folder({"a": {}, "b": b""}))))),
        )
        self.testing.commit()
        result = self.testing._read_archive_cache()
        self.assertEqual(
            {
                1: {},
                0: {"a": {}, "b": 0},
            },
            {k: _folder_data(v) for k, v in result.items()},
        )

    def test_read_archive_cache_should_return_empty_cache(self) -> None:
        cache_name = self.testing._get_archive_cache_name()
        cache_path = self.tmp.join(cache_name)
        self.testing.create_folder(self.tmp)
        self.testing.create_file(cache_path, b"")
        self.testing.commit()
        result = self.testing._read_archive_cache()
        self.assertEqual({}, result)

    def test_read_archive_cache_should_return_empty_if_no_cache(self) -> None:
        result = self.testing._read_archive_cache()
        self.assertEqual({}, result)

    def test_run_command_should_fail_if_not_exists(self) -> None:
        with self.assertRaises(RuntimeError):
            self.testing.run_command(["not_exists"])

    def test_run_command_should_fail_if_output_stderr(self) -> None:
        outputs_stderr = 'import sys; sys.stderr.write("a\n")'
        with self.assertRaises(RuntimeError):
            self.testing.run_command([executable, "-c", outputs_stderr])

    def test_run_command_should_fail_if_return_nonzero(self) -> None:
        returns_nonzero = "exit(1)"
        with self.assertRaises(RuntimeError):
            self.testing.run_command([executable, "-c", returns_nonzero])

    def test_run_command_should_return_trimmed_output_lines(self) -> None:
        testing = 'for l in [" a ", "", " ", " b "]: print(l)'
        result = self.testing.run_command([executable, "-c", testing])
        self.assertEqual(["a", "", "", "b"], result)

    def test_run_command_should_trim_output(self) -> None:
        testing = 'for l in ["", " ", "a", " ", ""]: print(l)'
        result = self.testing.run_command([executable, "-c", testing])
        self.assertEqual(["a"], result)

    def test_scan_archive_should_return_cached(self) -> None:
        self.testing.create_file(self.get_src(), b"test")
        self.testing.create_archive(
            self.get_arc(),
            {
                _path("file"): self.get_src(),
            },
        )
        self.testing.commit()
        first = self.testing.scan_archive(self.get_arc())
        second = self.testing.scan_archive(self.get_arc())
        self.assertIs(first, second)

    def test_scan_archive_should_scan_7zip(self) -> None:
        path = self.top.append("a.7z")
        # noinspection SpellCheckingInspection
        self.testing.create_file(
            path,
            decodebytes(
                b"N3q8ryccAASf6UZ8hwAAAAAAAAAiAAAAAAAAAHg9RFUBAAFhYQ"
                b"AAAIEzB64P2rHI9cJHeTuquUIETVslntxF05Ve33DJ1S9o3f4u"
                b"Qrn9GDRpjuIwAtDEABAjDzxNrZVShqfEaVTMBBgTJdduIUri2J"
                b"f3oAtmvCd2jTniBKuGxngSxPqD/2XZHnoqZs6fDU6LQqShU/Er"
                b"pGOFIxKlsu7shCDP2zOgAAAXBgYBCYCBAAcLAQABIwMBAQVdAB"
                b"AAAAyA4goBI72srgAA"
            ),
        )
        self.testing.commit()
        self.assertScanFolder(
            {
                "a": None,
                "a.txt": b"a",
                "a/A.txt": b"a",
                "a/aa": None,
                "a/aa/aaa.txt": b"",
                "a/ab": None,
                "b": None,
            },
            self.testing.scan_archive(path),
        )

    def test_scan_archive_should_scan_rar(self) -> None:
        path = self.top.append("a.rar")
        # noinspection SpellCheckingInspection
        self.testing.create_file(
            path,
            decodebytes(
                b"UmFyIRoHAQDz4YLrCwEFBwAGAQGAgIAASRbERh0CAoEABoEAtI"
                b"MCENYYZEO+t+iAAAEHYS9BLnR4dGEu9JvKIgICgAAGgAC0gwLG"
                b"TxlkAAAAAIAAAQxhL2FhL2FhYS50eHQfi6fCGwICgQAGgQC0gw"
                b"IO1hhkQ7636IAAAQVhLnR4dGF46K89GAICAAcA/YMBgmkZZAAA"
                b"AACAAAEEYS9hYtPp1vQYAgIABwD9gwHGTxlkAAAAAIAAAQRhL2"
                b"FhXzSnJhUCAgAHAP2DAYJpGWQAAAAAgAABAWFJjcEWFQICAAcA"
                b"/YMB1GkZZAAAAACAAAEBYh13VlEDBQQA"
            ),
        )
        self.testing.commit()
        self.assertScanFolder(
            {
                "a": None,
                "a.txt": b"a",
                "a/A.txt": b"a",
                "a/aa": None,
                "a/aa/aaa.txt": b"",
                "a/ab": None,
                "b": None,
            },
            self.testing.scan_archive(path),
        )

    def test_scan_archive_should_write_cache(self) -> None:
        self.testing.create_file(self.get_src(), b"test")
        self.testing.create_archive(
            self.get_arc(),
            {
                _path("file"): self.get_src(),
            },
        )
        self.testing.commit()
        self.testing.scan_archive(self.get_arc())
        result = self.testing.scan_folder(self.tmp)
        cache_name = self.testing._get_archive_cache_name()
        self.assertIn(cache_name, result.files)
        self.assertLess(0, result.files[cache_name].size)

    def test_temporary_change_should_reset_namespace(self) -> None:
        self.testing.create_file(self.get_src(), b"1")
        self.testing.commit()
        self.testing.delete_file(self.get_src())
        self.testing.commit()
        self.testing.create_file(self.get_src(), b"1")
        self.testing.commit()
        self.testing.temporary = self.get_dst()
        self.testing.delete_file(self.get_src())
        self.testing.commit(no_cleanup=True)
        self.assertEqual(
            {
                "tmp": {},
                "top": {
                    "dst": {
                        "1": {
                            "1": 1,
                        },
                    },
                },
            },
            _simplify(self.testing.scan_folder(self.path)),
        )

    def test_temporary_same_value_should_not_reset_namespace(self) -> None:
        self.testing.create_file(self.get_src(), b"1")
        self.testing.commit()
        self.testing.delete_file(self.get_src())
        self.testing.commit(no_cleanup=True)
        self.testing.create_file(self.get_src(), b"1")
        self.testing.commit()
        self.testing.temporary = self.tmp
        self.testing.delete_file(self.get_src())
        self.testing.commit(no_cleanup=True)
        self.assertEqual(
            {
                "tmp": {
                    "1": {
                        "2": 1,
                    },
                },
                "top": {},
            },
            _simplify(self.testing.scan_folder(self.path)),
        )

    def test_temporary_should_be_cache_by_default(self) -> None:
        self.assertIs(self.tmp, self.testing.temporary)

    def test_write_archive_cache_should_append_cache_file(self) -> None:
        cache_name = self.testing._get_archive_cache_name()
        self.testing.create_folder(self.tmp)
        self.testing.create_file(self.tmp.join(cache_name), b"test")
        self.testing.commit()
        self.testing._write_archive_cache(1, _folder())
        result = self.testing.scan_folder(self.tmp)
        self.assertIn(cache_name, result.files)
        self.assertLess(4, result.files[cache_name].size)

    def test_write_archive_cache_should_create_cache_file(self) -> None:
        cache_name = self.testing._get_archive_cache_name()
        self.testing.create_folder(self.tmp)
        self.testing.commit()
        self.testing._write_archive_cache(1, _folder())
        result = self.testing.scan_folder(self.tmp)
        self.assertIn(cache_name, result.files)
        self.assertLess(0, result.files[cache_name].size)

    def test_write_archive_cache_should_create_parent_directory(self) -> None:
        cache_name = self.testing._get_archive_cache_name()
        self.testing._write_archive_cache(1, _folder())
        result = self.testing.scan_folder(self.tmp)
        self.assertIn(cache_name, result.files)
        self.assertLess(0, result.files[cache_name].size)

    def test_write_crc_cache_should_append_cache(self) -> None:
        cache = self.testing._get_crc_cache_name()
        self.testing._write_crc_cache(1, 2)
        result_before = self.testing.scan_folder(self.path)
        size_before = result_before.folders[self.tmp.leaf].files[cache].size
        self.testing._write_crc_cache(3, 4)
        result_after = self.testing.scan_folder(self.path)
        size_after = result_after.folders[self.tmp.leaf].files[cache].size
        self.assertGreater(size_after, size_before)

    def test_write_crc_cache_should_create_cache(self) -> None:
        self.create_filesystem(True)._write_crc_cache(1, 2)
        cache = self.testing._get_crc_cache_name()
        result = self.testing.scan_folder(self.top)
        self.assertIn(cache, result.folders[self.src.leaf].files)
        self.assertGreater(result.folders[self.src.leaf].files[cache].size, 0)

    def test_write_crc_cache_should_create_parent(self) -> None:
        self.create_filesystem(True)._write_crc_cache(1, 2)
        self.assertIn(
            self.src.leaf,
            self.testing.scan_folder(self.top).folders,
        )

    def test_write_crc_cache_should_fail_if_cache_is_folder(self) -> None:
        cache = self.tmp.join(self.testing._get_crc_cache_name())
        self.testing.create_folder(cache.branch)
        self.testing.create_folder(cache)
        self.testing.commit()
        with self.assertRaises(IsADirectoryError):
            self.testing._write_crc_cache(1, 2)

    def test_write_crc_cache_should_fail_if_parent_is_file(self) -> None:
        self.testing.create_file(self.tmp, b"")
        self.testing.commit()
        with self.assertRaises(NotADirectoryError):
            self.testing._write_crc_cache(1, 2)
