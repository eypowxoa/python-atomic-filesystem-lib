from base64 import decodebytes
from base64 import encodebytes
from binascii import crc32
from collections.abc import Callable
from collections.abc import Generator
from collections.abc import Iterable
from collections.abc import Mapping
from collections.abc import Set
from datetime import datetime
from functools import cached_property
from json import dumps
from json import loads
from math import floor
from os import mkdir
from os import remove
from os import rmdir
from os import scandir
from os import stat
from os.path import exists
from os.path import isdir
from os.path import isfile
from pickle import HIGHEST_PROTOCOL
from pickle import UnpicklingError
from pickle import dump
from pickle import load
from re import DOTALL
from re import IGNORECASE
from re import UNICODE
from re import compile
from re import escape
from shutil import copyfile
from shutil import move
from shutil import which
from struct import calcsize
from struct import iter_unpack
from struct import pack
from subprocess import DEVNULL
from subprocess import PIPE
from subprocess import Popen
from typing import Any
from typing import Protocol
from typing import Self
from typing import TypeAlias

from virtual_path_lib import VirtualPath

_Cleanup: TypeAlias = Callable[[], None]
_Rollback: TypeAlias = Callable[[], None]
_ActionResult: TypeAlias = tuple[_Rollback, _Cleanup | None]
_Action: TypeAlias = Callable[[], _ActionResult]
_FileContent: TypeAlias = bytes | str | Iterable[bytes | str]


def _copy_folder(
    fs: "FilesystemProtocol",
    src: VirtualPath,
    dst: VirtualPath,
    content: "Folder",
) -> None:
    fs.create_folder(dst)
    for folder_path, folder in content.folders.items():
        _copy_folder(
            fs,
            src.join(folder_path),
            dst.join(folder_path),
            folder,
        )
    for file_path in content.files.keys():
        fs.copy_file(src.join(file_path), dst.join(file_path))


def _create_archive_folder(
    fs: "FilesystemProtocol",
    arc: VirtualPath,
    src: VirtualPath,
    dst: VirtualPath,
    content: "Folder",
) -> None:
    dst_src: dict[VirtualPath, VirtualPath] = dict()
    found = content.search("**")
    for file in sorted(found.files.keys()):
        dst_src[dst.join(file)] = src.join(file)
    fs.create_archive(arc, dst_src)


def _delete_folder_content(
    fs: "FilesystemProtocol", src: VirtualPath, content: "Folder"
) -> None:
    found = content.search("**")
    for file in sorted(found.files.keys(), reverse=True):
        fs.delete_file(src.join(file))
    for folder in sorted(found.folders.keys(), reverse=True):
        fs.delete_folder(src.join(folder))


def _extract_archive_folder(
    fs: "FilesystemProtocol",
    arc: VirtualPath,
    src: VirtualPath,
    dst: VirtualPath,
    content: "Folder",
) -> None:
    parent_list: set[VirtualPath] = set()
    src_dst: dict[VirtualPath, VirtualPath] = dict()
    for path in content.search("**", files=True).paths:
        src_dst[src.join(path)] = dst.join(path)
        parent_list.update(path.parents)
    for parent in sorted(parent_list):
        fs.create_folder(dst.join(parent))
    fs.extract_archive(arc, src_dst)


def _move_folder_content(
    fs: "FilesystemProtocol",
    src: VirtualPath,
    dst: VirtualPath,
    content: "Folder",
) -> None:
    fs.create_folder(dst)
    for folder_path, folder in content.folders.items():
        _move_folder_content(
            fs,
            src.join(folder_path),
            dst.join(folder_path),
            folder,
        )
    for file_path in content.files.keys():
        fs.move_file(src.join(file_path), dst.join(file_path))
    fs.delete_folder(src)


class File:
    def __init__(
        self,
        crc: int = 0,
        size: int = 0,
        time: int = 0,
    ):
        self._crc = crc
        self._size = size
        self._time = time

    def __repr__(self) -> str:
        return "File[%u, %u, %u, %u]" % (
            id(self),
            self.crc,
            self.size,
            self.time,
        )

    def clone(self) -> Self:
        return File(self.crc, self.size, self.time)

    @property
    def crc(self) -> int:
        return self._crc

    @property
    def hash(self) -> int:
        return (self.size * (2**32)) + self.crc

    @property
    def size(self) -> int:
        return self._size

    @property
    def time(self) -> int:
        return self._time


class Folder:
    def __init__(self):
        self._files: dict[VirtualPath, File] = dict()
        self._folders: dict[VirtualPath, Self] = dict()

    @staticmethod
    def _get_search_components(
        pattern: str | VirtualPath | Iterable[str | VirtualPath],
    ) -> list[tuple[bool, str]]:
        result: list[tuple[bool, str]] = list()
        pattern_list: list[str | VirtualPath] = list()
        if isinstance(pattern, str) or isinstance(pattern, VirtualPath):
            pattern_list.append(pattern)
        else:
            pattern_list.extend(pattern)
        for item in pattern_list:
            if isinstance(item, str):
                for template_component in item.split("/"):
                    result.append((True, template_component))
            elif not item:
                result.append((False, ""))
            else:
                while item:
                    result.append((False, item.root.basename))
                    item = item.trunk
        return result

    @staticmethod
    def _get_search_tag(component_list: list[tuple[bool, str]]) -> str:
        result: list[str] = list()

        for is_template, component in component_list:
            result.append(("#%s#" if is_template else '"%s"') % (component,))

        return "/".join(result)

    @staticmethod
    def create_from_folder_data(data: "FolderData") -> "Folder":
        result = Folder()
        result._files.update(data.files.items())
        for path, folder in data.folders.items():
            result._folders[path] = Folder.create_from_folder_data(folder)
        return result

    @property
    def files(self) -> Mapping[VirtualPath, File]:
        return self._files

    @property
    def folders(self) -> Mapping[VirtualPath, Self]:
        return self._folders

    def hash(self) -> int:
        result = 0
        for file_path, file in self.files.items():
            file_name_crc = crc32(file_path.basename.encode("utf8"))
            result = result + file.hash + file_name_crc
        for folder_path, folder in self.folders.items():
            folder_name_crc = crc32(folder_path.basename.encode("utf8"))
            result = result + folder.hash() + folder_name_crc
        return result

    @cached_property
    def index(self) -> "FolderSearchResult":
        return self.search("**")

    @property
    def is_empty(self) -> bool:
        return (not self.files) and (not self.folders)

    def lower(self) -> dict[VirtualPath, set[VirtualPath]]:
        result: dict[VirtualPath, set[VirtualPath]] = dict()
        for file in self.files.keys():
            result.setdefault(file.lower, set()).add(file)
        for folder in self.folders.keys():
            result.setdefault(folder.lower, set()).add(folder)
        return result

    def search(
        self,
        pattern: str | VirtualPath | Iterable[str | VirtualPath],
        files: bool | None = None,
        folders: bool | None = None,
        sensitive: bool = False,
    ) -> "FolderSearchResult":
        found_files: set[tuple[VirtualPath, File]] = set()
        found_folders: set[tuple[VirtualPath, Folder]] = set()
        search_files = (folders is None) if files is None else files
        search_folders = (files is None) if folders is None else folders
        is_sensitive = sensitive
        component_list = self._get_search_components(pattern)
        search_tag = self._get_search_tag(component_list)
        if (not search_files) and (not search_folders):
            return FolderSearchResult(found_files, found_folders, search_tag)
        found_folders.add((VirtualPath(), self))
        for is_template, component in component_list:
            if not component:
                raise RuntimeError('Empty component in "%s".' % search_tag)
            new_files: list[tuple[VirtualPath, File]] = list()
            new_folders: list[tuple[VirtualPath, Folder]] = list()
            if is_template and (component == "*"):
                for path, found in found_folders:
                    for file_path, file in found.files.items():
                        new_files.append((path.join(file_path), file))
                    for folder_path, folder in found.folders.items():
                        new_folders.append((path.join(folder_path), folder))
                found_files.clear()
                found_files.update(new_files)
                found_folders.clear()
                found_folders.update(new_folders)
                continue
            if is_template and (component == "**"):
                for item in found_folders:
                    buffer: set[tuple[VirtualPath, Folder]] = {item}
                    while buffer:
                        last_path, last_folder = buffer.pop()
                        file_items = last_folder.files.items()
                        for file_path, file in file_items:
                            next_path = last_path.join(file_path)
                            new_files.append((next_path, file))
                        folder_items = last_folder.folders.items()
                        for folder_path, folder in folder_items:
                            next_path = last_path.join(folder_path)
                            new_folders.append((next_path, folder))
                            buffer.add((next_path, folder))
                found_files.update(new_files)
                found_folders.update(new_folders)
                continue
            if is_template and (component == "?"):
                for path, found in found_folders:
                    for file_path, file in found.files.items():
                        new_files.append((path.join(file_path), file))
                    for folder_path, folder in found.folders.items():
                        new_folders.append((path.join(folder_path), folder))
                found_files.update(new_files)
                found_folders.update(new_folders)
                continue
            regext_flags = DOTALL | UNICODE
            if not is_sensitive:
                regext_flags = regext_flags | IGNORECASE
            if is_template:
                template = compile(
                    "^%s$" % (".*?".join(map(escape, component.split("*")))),
                    regext_flags,
                )
            else:
                template = compile("^%s$" % (escape(component),), regext_flags)
            for path, found in found_folders:
                for file_path, file in found.files.items():
                    if template.match(file_path.basename):
                        new_files.append((path.join(file_path), file))
                for folder_path, folder in found.folders.items():
                    if template.match(folder_path.basename):
                        new_folders.append((path.join(folder_path), folder))
            found_files.clear()
            found_files.update(new_files)
            found_folders.clear()
            found_folders.update(new_folders)
        result_folders = filter(lambda x: x[0], found_folders)
        return FolderSearchResult(
            files=found_files if search_files else [],
            folders=result_folders if search_folders else [],
            tag=search_tag,
        )


class FolderData:
    def __init__(self):
        self.files: dict[VirtualPath, File] = dict()
        self.folders: dict[VirtualPath, Self] = dict()

    def add_file(self, path: VirtualPath, file: File) -> None:
        if not path.trunk:
            if path in self.folders:
                raise FileExistsError('Already exists "%s".' % (path,))
            if path in self.files:
                raise FileExistsError('Already exists "%s".' % (path,))
            self.files[path] = file
            return
        if path.root in self.files:
            raise NotADirectoryError('Not a directory "%s".' % (path,))
        if path.root not in self.folders:
            self.folders[path.root] = FolderData()
        self.folders[path.root].add_file(path.trunk, file)


class FolderSearchItem:
    def __init__(
        self,
        file: File | None,
        folder: Folder | None,
        path: VirtualPath,
        tag: str,
    ):
        if (file is None) and (folder is None):
            raise RuntimeError(
                'VirtualPath "%s" is expected to be a file or folder'
                ' but found something else when searching "%s".' % (path, tag)
            )
        if (file is not None) and (folder is not None):
            raise RuntimeError(
                'VirtualPath "%s" is expected to be a file or folder'
                ' but found both when searching "%s".' % (path, tag)
            )
        self._file: File | None = file
        self._folder: Folder | None = folder
        self._path: VirtualPath = path
        self._tag: str = tag

    @property
    def file(self) -> File:
        result = self._file
        if result is None:
            raise IsADirectoryError(
                'VirtualPath "%s" expected to be a file,'
                ' but found folder when searching "%s".' % (self.path, self._tag)
            )
        return result

    @property
    def file_path(self) -> VirtualPath:
        _ = self.file
        return self.path

    @property
    def folder(self) -> Folder:
        result = self._folder
        if result is None:
            raise NotADirectoryError(
                'VirtualPath "%s" expected to be a folder,'
                ' but found file when searching "%s".' % (self.path, self._tag)
            )
        return result

    @property
    def folder_path(self) -> VirtualPath:
        _ = self.folder
        return self.path

    @property
    def path(self) -> VirtualPath:
        return self._path

    @property
    def tag(self) -> str:
        return self._tag


class FolderSearchResult:
    def __init__(
        self,
        files: Iterable[tuple[VirtualPath, File]],
        folders: Iterable[tuple[VirtualPath, Folder]],
        tag: str,
    ):
        self._any: FolderSearchItem | None = None
        self._files: dict[VirtualPath, File] = dict()
        for file_path, file_item in files:
            if file_path in self._files:
                raise RuntimeError(
                    'VirtualPath "%s" duplicates multiple times'
                    ' when searching "%s".' % (file_path, tag)
                )
            self._files[file_path] = file_item
        self._folders: dict[VirtualPath, Folder] = dict()
        for folder_path, folder_item in folders:
            if (folder_path in self._files) or (folder_path in self._folders):
                raise RuntimeError(
                    'VirtualPath "%s" duplicates multiple times'
                    ' when searching "%s".' % (folder_path, tag)
                )
            self._folders[folder_path] = folder_item
        self._paths: set[VirtualPath] | None = None
        self._single: FolderSearchItem | None = None
        self._tag: str = tag

    def _item(self, path: VirtualPath) -> FolderSearchItem:
        return FolderSearchItem(
            self.files.get(path, None),
            self.folders.get(path, None),
            path,
            self._tag,
        )

    @property
    def any(self) -> FolderSearchItem:
        result = self._any
        if result is None:
            paths = iter(self.paths)
            try:
                first = next(paths)
            except StopIteration:
                raise FileNotFoundError(
                    "Not found any path" ' when searching "%s".' % (self._tag,)
                )
            result = self._item(first)
            self._any = result
        return result

    @property
    def files(self) -> Mapping[VirtualPath, File]:
        return self._files

    @property
    def folders(self) -> Mapping[VirtualPath, Folder]:
        return self._folders

    @property
    def paths(self) -> Set[VirtualPath]:
        result = self._paths
        if result is None:
            result = set(self.files.keys())
            result = result.union(self.folders.keys())
            self._paths = result
        return result

    @property
    def single(self) -> FolderSearchItem:
        result = self._single
        if result is None:
            paths = iter(self.paths)
            try:
                first = next(paths)
                try:
                    second = next(paths)
                    raise FileExistsError(
                        "Found more than one path,"
                        ' for example "%s" and "%s",'
                        ' when searching "%s".' % (first, second, self._tag)
                    )
                except StopIteration:
                    result = self._item(first)
                    self._single = result
            except StopIteration:
                raise FileNotFoundError(
                    "Not found a single path" ' when searching "%s".' % (self._tag,)
                )
        return result


class FilesystemProtocol(Protocol):
    def commit(self) -> None:
        raise NotImplementedError()

    def copy_file(self, src: VirtualPath, dst: VirtualPath) -> None:
        raise NotImplementedError()

    def copy_folder(self, src: VirtualPath, dst: VirtualPath, content: Folder) -> None:
        raise NotImplementedError()

    def create_archive(
        self, arc: VirtualPath, dst_src: dict[VirtualPath, VirtualPath]
    ) -> None:
        raise NotImplementedError()

    def create_archive_folder(
        self,
        arc: VirtualPath,
        src: VirtualPath,
        dst: VirtualPath,
        content: Folder,
    ) -> None:
        raise NotImplementedError()

    def create_file(self, dst: VirtualPath, data: _FileContent) -> None:
        raise NotImplementedError()

    def create_folder(self, dst: VirtualPath) -> None:
        raise NotImplementedError()

    def delete_file(self, src: VirtualPath, skip_missing: bool = False) -> None:
        raise NotImplementedError()

    def delete_folder(self, src: VirtualPath) -> None:
        raise NotImplementedError()

    def delete_folder_content(self, src: VirtualPath, content: Folder) -> None:
        raise NotImplementedError()

    def extract_archive(
        self, arc: VirtualPath, src_dst: dict[VirtualPath, VirtualPath]
    ) -> None:
        raise NotImplementedError()

    def extract_archive_folder(
        self,
        arc: VirtualPath,
        src: VirtualPath,
        dst: VirtualPath,
        content: Folder,
    ) -> None:
        raise NotImplementedError()

    def load_file(self, src: VirtualPath) -> Generator[bytes]:
        raise NotImplementedError()

    def move_file(self, src: VirtualPath, dst: VirtualPath) -> None:
        raise NotImplementedError()

    def move_folder(self, src: VirtualPath, dst: VirtualPath) -> None:
        raise NotImplementedError()

    def move_folder_content(
        self,
        src: VirtualPath,
        dst: VirtualPath,
        content: Folder,
    ) -> None:
        raise NotImplementedError()

    def save_file(self, dst: VirtualPath, data: _FileContent) -> None:
        raise NotImplementedError()

    def scan_archive(self, arc: VirtualPath) -> Folder:
        raise NotImplementedError()

    def scan_file(self, src: VirtualPath) -> File:
        raise NotImplementedError()

    def scan_folder(self, src: VirtualPath) -> Folder:
        raise NotImplementedError()


class MemoryFilesystem:
    def __init__(self):
        self._actions: list[tuple[str, Callable[[], Callable[[], None]]]] = []
        self._files: dict[File, bytes] = dict()
        self._structure: FolderData = FolderData()

    @staticmethod
    def _assert_archive(src: VirtualPath) -> None:
        extension = ".json"
        if src.extension != extension:
            raise RuntimeError(
                'VirtualPath "%s" expected to be %s archive,'
                ' but it have extension "%s".' % (src, extension, src.extension)
            )

    def _assert_committed(self) -> None:
        if self._actions:
            raise RuntimeError("Not committed.")

    def _assert_file(self, src: VirtualPath) -> None:
        parent = self._get_folder(src.branch)

        if src.leaf in parent.folders:
            raise IsADirectoryError(
                'VirtualPath "%s" must be a file,'
                ' but it is a folder in "%s".' % (src, src.branch)
            )

        if src.leaf not in parent.files:
            raise FileNotFoundError(
                'VirtualPath "%s" must be a file,'
                ' but it is not exists in "%s".' % (src, src.branch)
            )

    def _assert_folder(self, src: VirtualPath) -> None:
        parent = self._get_folder(src.branch)

        if src.leaf in parent.files:
            raise NotADirectoryError(
                'VirtualPath "%s" must be a folder,'
                ' but it is a file in "%s".' % (src, src.branch)
            )

        if src.leaf not in parent.folders:
            raise FileNotFoundError(
                'VirtualPath "%s" must be a folder,'
                ' but it is not exists in "%s".' % (src, src.branch)
            )

    def _assert_missing(self, src: VirtualPath) -> None:
        parent = self._get_folder(src.branch)

        if src.leaf in parent.files:
            raise FileExistsError(
                'VirtualPath "%s" must not exists,' " but it is a file." % (src,)
            )

        if src.leaf in parent.folders:
            raise FileExistsError(
                'VirtualPath "%s" must not exists,' " but it is a folder." % (src,)
            )

    def _get_bytes(self, data: _FileContent) -> bytes:
        if isinstance(data, bytes):
            return data

        if isinstance(data, str):
            return data.encode("utf8")

        return b"".join(map(self._get_bytes, data))

    def _get_folder(self, src: VirtualPath) -> FolderData:
        node = self._structure
        item = src

        while item:
            if item.root in node.files:
                raise NotADirectoryError(
                    'Folder "%s" expected to be a folder,'
                    ' but "%s" is a file.' % (src, item)
                )
            if item.root not in node.folders:
                raise FileNotFoundError(
                    'Folder "%s" not exists'
                    ' because not exists path "%s".' % (src, item)
                )
            node = node.folders[item.root]
            item = item.trunk

        return node

    def commit(self):
        rollback_list: list[Callable[[], None]] = list()
        try:
            for item in self._actions:
                action = item[1]
                rollback_list.append(action())
        except BaseException:
            for rollback in reversed(rollback_list):
                rollback()
            raise
        finally:
            self._actions.clear()

    def copy_file(self, src: VirtualPath, dst: VirtualPath) -> None:
        def action() -> Callable[[], None]:
            self._assert_file(src)
            self._assert_missing(dst)

            src_parent = self._get_folder(src.branch)
            dst_parent = self._get_folder(dst.branch)
            dst_parent.files[dst.leaf] = src_parent.files[src.leaf].clone()

            def rollback() -> None:
                del dst_parent.files[dst.leaf]

            return rollback

        self._actions.append(('Copy file "%s" to "%s".' % (src, dst), action))

    def copy_folder(self, src: VirtualPath, dst: VirtualPath, content: Folder) -> None:
        _copy_folder(self, src, dst, content)

    def create_archive(
        self, arc: VirtualPath, dst_src: dict[VirtualPath, VirtualPath]
    ) -> None:
        def convert() -> dict:
            root = dict()

            for dst, src in dst_src.items():
                data = root

                while dst.trunk:
                    data = data.setdefault(str(dst.root), dict())
                    dst = dst.trunk

                self._assert_file(src)

                file = self._get_folder(src.branch).files[src.leaf]
                content = self._files[file]
                base64 = encodebytes(content).decode("utf8")

                data[str(dst.root)] = base64

            return root

        def action() -> Callable[[], None]:
            self._assert_archive(arc)
            self._assert_missing(arc)

            if not dst_src:
                raise RuntimeError(
                    'Archive "%s" can not be created'
                    " because dst_src is empty." % (arc,)
                )

            leaf = arc.leaf
            parent = self._get_folder(arc.branch)

            content = dumps(convert(), indent="\t").encode("utf8")
            file = File(crc32(content), len(content), 0)

            parent.files[leaf] = file

            self._files[file] = content

            def rollback() -> None:
                del self._files[file]
                del parent.files[leaf]

            return rollback

        message = 'Create archive "%s" with %s.' % (
            arc,
            dumps(
                dict(
                    map(
                        lambda x: (str(x[0]), str(x[1])),
                        dst_src.items(),
                    )
                )
            ),
        )

        self._actions.append((message, action))

    def create_archive_folder(
        self,
        arc: VirtualPath,
        src: VirtualPath,
        dst: VirtualPath,
        content: Folder,
    ) -> None:
        _create_archive_folder(self, arc, src, dst, content)

    def create_file(self, dst: VirtualPath, data: _FileContent) -> None:
        def action() -> Callable[[], None]:
            self._assert_missing(dst)

            leaf = dst.leaf
            parent = self._get_folder(dst.branch)
            content = self._get_bytes(data)
            file = File(crc32(content), len(content), 0)

            parent.files[leaf] = file

            self._files[file] = content

            def rollback() -> None:
                del self._files[file]
                del parent.files[leaf]

            return rollback

        self._actions.append(('Create file "%s".' % (dst,), action))

    def create_folder(self, dst: VirtualPath) -> None:
        def action() -> Callable[[], None]:
            self._assert_missing(dst)

            leaf = dst.leaf
            parent = self._get_folder(dst.branch)

            parent.folders[leaf] = FolderData()

            def rollback() -> None:
                del parent.folders[leaf]

            return rollback

        self._actions.append(('Create folder "%s".' % (dst,), action))

    def delete_file(self, src: VirtualPath, skip_missing: bool = False) -> None:
        def action() -> Callable[[], None]:
            try:
                self._assert_file(src)
            except FileNotFoundError:
                if skip_missing:

                    def empty() -> None:
                        pass

                    return empty
                raise

            leaf = src.leaf
            parent = self._get_folder(src.branch)
            file = parent.files[leaf]

            del parent.files[leaf]

            def rollback() -> None:
                parent.files[leaf] = file

            return rollback

        return self._actions.append(('Delete file "%s".' % (src,), action))

    def delete_folder(self, src: VirtualPath) -> None:
        def action() -> Callable[[], None]:
            self._assert_folder(src)

            leaf = src.leaf
            parent = self._get_folder(src.branch)

            if parent.folders[leaf].files:
                example = next(iter(parent.folders[leaf].files))
                raise RuntimeError(
                    'Folder "%s" must be empty to be deleted,'
                    ' but contains file "%s".' % (src, example)
                )

            if parent.folders[leaf].folders:
                example = next(iter(parent.folders[leaf].folders.keys()))
                raise RuntimeError(
                    'Folder "%s" must be empty to be deleted,'
                    ' but contains folder "%s".' % (src, example)
                )

            del parent.folders[leaf]

            def rollback() -> None:
                parent.folders[leaf] = FolderData()

            return rollback

        self._actions.append(('Delete folder "%s".' % (src,), action))

    def delete_folder_content(self, src: VirtualPath, content: Folder) -> None:
        _delete_folder_content(self, src, content)

    def extract_archive(
        self, arc: VirtualPath, src_dst: dict[VirtualPath, VirtualPath]
    ) -> None:
        rollback_files: list[tuple[FolderData, VirtualPath]] = list()

        def find(src: VirtualPath, structure: Folder) -> File:
            if src.trunk:
                return find(src.trunk, structure.folders[src.root])
            return structure.files[src]

        def action() -> Callable[[], None]:
            def rollback() -> None:
                for a, b in rollback_files:
                    del self._files[a.files[b]]
                    del a.files[b]

            if not src_dst:
                return rollback

            self._assert_file(arc)
            self._assert_archive(arc)

            structure, items = self.read_archive(arc)

            for src, dst in src_dst.items():
                self._assert_missing(dst)

                dst_parent = self._get_folder(dst.branch)

                src_file = find(src, structure)
                content = items[src_file]
                dst_file = src_file.clone()

                dst_parent.files[dst.leaf] = dst_file

                self._files[dst_file] = content

                rollback_files.append((dst_parent, dst.leaf))

            return rollback

        message = 'Extract archive "%s" with %s.' % (
            arc,
            dumps(
                dict(
                    map(
                        lambda x: (str(x[0]), str(x[1])),
                        src_dst.items(),
                    )
                )
            ),
        )
        self._actions.append((message, action))

    def extract_archive_folder(
        self,
        arc: VirtualPath,
        src: VirtualPath,
        dst: VirtualPath,
        content: Folder,
    ) -> None:
        _extract_archive_folder(self, arc, src, dst, content)

    def load_file(self, src: VirtualPath) -> Generator[bytes]:
        def action() -> Generator[bytes]:
            self._assert_committed()
            self._assert_file(src)

            leaf = src.leaf
            parent = self._get_folder(src.branch)

            yield b""

            file = parent.files[leaf]
            content = self._files[file]

            if content != b"":
                yield content

        generator = action()

        next(generator)

        return generator

    def move_file(self, src: VirtualPath, dst: VirtualPath) -> None:
        def action() -> Callable[[], None]:
            self._assert_file(src)
            self._assert_missing(dst)

            src_parent = self._get_folder(src.branch)
            dst_parent = self._get_folder(dst.branch)

            dst_parent.files[dst.leaf] = src_parent.files[src.leaf]
            del src_parent.files[src.leaf]

            def rollback() -> None:
                src_parent.files[src.leaf] = dst_parent.files[dst.leaf]
                del dst_parent.files[dst.leaf]

            return rollback

        self._actions.append(('Move file "%s" to "%s".' % (src, dst), action))

    def move_folder(self, src: VirtualPath, dst: VirtualPath) -> None:
        def action() -> Callable[[], None]:
            self._assert_folder(src)
            self._assert_missing(dst)

            src_parent = self._get_folder(src.branch)
            dst_parent = self._get_folder(dst.branch)

            dst_parent.folders[dst.leaf] = src_parent.folders[src.leaf]
            del src_parent.folders[src.leaf]

            def rollback() -> None:
                src_parent.folders[src.leaf] = dst_parent.folders[dst.leaf]
                del dst_parent.folders[dst.leaf]

            return rollback

        message = 'Move folder "%s" to "%s".' % (src, dst)
        self._actions.append((message, action))

    def move_folder_content(
        self,
        src: VirtualPath,
        dst: VirtualPath,
        content: Folder,
    ) -> None:
        _move_folder_content(self, src, dst, content)

    def read_archive(self, arc: VirtualPath) -> tuple[Folder, dict[File, bytes]]:
        self._assert_file(arc)
        self._assert_archive(arc)

        leaf = arc.leaf
        parent = self._get_folder(arc.branch)

        data = loads(self._files[parent.files[leaf]])

        if not isinstance(data, dict):
            raise RuntimeError('Archive "%s" is not in json format.' % (arc,))

        files: dict[File, bytes] = dict()
        root = FolderData()

        def fill(source: dict, target: FolderData) -> None:
            for k, v in source.items():
                sub_path = VirtualPath(k)
                if isinstance(v, dict):
                    sub_folder = FolderData()
                    fill(v, sub_folder)
                    target.folders[sub_path] = sub_folder
                else:
                    content = decodebytes(v.encode("utf8"))
                    sub_file = File(crc32(content), len(content), 0)
                    target.files[sub_path] = sub_file
                    files[sub_file] = content

        fill(data, root)

        return Folder.create_from_folder_data(root), files

    def save_file(self, dst: VirtualPath, data: _FileContent) -> None:
        tmp = dst.branch.append("%s.tmp" % dst.basename)
        self.create_file(tmp, data)
        self.delete_file(dst, skip_missing=True)
        self.move_file(tmp, dst)

    def scan_archive(self, arc: VirtualPath) -> Folder:
        self._assert_committed()

        return self.read_archive(arc)[0]

    def scan_file(self, src: VirtualPath) -> File:
        self._assert_committed()
        self._assert_file(src)

        return self._get_folder(src.branch).files[src.leaf]

    def scan_folder(self, src: VirtualPath) -> Folder:
        self._assert_committed()

        return Folder.create_from_folder_data(self._get_folder(src))


class RealFilesystem:
    def __init__(self, cache: VirtualPath):
        archive_cache_path = cache.join(self._get_archive_cache_name())
        self._actions: list[tuple[str, _Action]] = list()
        self._archive_cache_path: VirtualPath = archive_cache_path
        self._archive_cache: dict[int, Folder] = self._read_archive_cache()
        self._cleanup: list[Callable[[], None]] = list()
        self._crc_cache: dict[int, int] = dict()
        self._crc_format: str = "!QQ"
        self._crc_path: VirtualPath = cache.join(self._get_crc_cache_name())
        self._rollback: list[_Rollback] = list()
        self._temporary: VirtualPath = cache
        self._temporary_created: bool = False
        self._temporary_namespace: VirtualPath = VirtualPath()
        self._temporary_number: int = 0
        self._read_crc_cache()

    def _assert_committed(self) -> None:
        if self._actions:
            raise RuntimeError("Not committed.")

    @staticmethod
    def _assert_directory(path: VirtualPath) -> None:
        if isfile(str(path)):
            raise NotADirectoryError("%s not a directory" % path)

    @staticmethod
    def _assert_exists(path: VirtualPath) -> None:
        if not exists(str(path)):
            raise FileNotFoundError("not exists %s." % path)

    @staticmethod
    def _assert_file(path: VirtualPath) -> None:
        if isdir(str(path)):
            raise IsADirectoryError("%s is a directory" % path)

    @staticmethod
    def _assert_missing(path: VirtualPath) -> None:
        if exists(str(path)):
            raise FileExistsError("%s already exists" % path)

    @staticmethod
    def _get_archive_cache_key(crc: int, size: int) -> int:
        return crc32(("~%u~%u" % (crc, size)).encode("utf8"))

    @staticmethod
    def _get_archive_cache_name() -> VirtualPath:
        return VirtualPath("archive_cache.bin")

    def _get_crc(self, path: VirtualPath, size: int, time: int) -> int:
        key = self._get_crc_cache_key(path, size, time)
        try:
            return self._crc_cache[key]
        except KeyError:
            crc: int = 0
            with open(str(path), "rb") as target_file:
                crc_buffer = target_file.read(1_000_000)
                while crc_buffer:
                    crc = crc32(crc_buffer, crc)
                    crc_buffer = target_file.read(1_000_000)
            self._write_crc_cache(key, crc)
            self._crc_cache[key] = crc
            return self._crc_cache[key]

    @staticmethod
    def _get_crc_cache_key(path: VirtualPath, size: int, time: int) -> int:
        return crc32(("~%u~%u~%s" % (size, time, path)).encode("utf8"))

    @staticmethod
    def _get_crc_cache_name() -> VirtualPath:
        return VirtualPath("crc_cache.bin")

    def _get_temporary_next(self) -> VirtualPath:
        self._temporary_number = self._temporary_number + 1
        return self._get_temporary_root().append("%u" % self._temporary_number)

    def _get_temporary_root(self) -> VirtualPath:
        if self._temporary_created:
            return self._temporary_namespace

        try:
            mkdir(str(self._temporary))
        except FileExistsError:
            pass

        limit = 9

        namespace = 1
        while not self._temporary_created and (limit > 0):
            limit = limit - 1
            self._temporary_namespace = self._temporary.append(str(namespace))
            try:
                mkdir(str(self._temporary_namespace))
            except FileExistsError:
                namespace = namespace + 1
            else:
                self._temporary_created = True

        if not self._temporary_created:
            raise RuntimeError("Too many leftover temporary files.")

        return self._temporary_namespace

    def _read_archive_cache(self) -> dict[int, Folder]:
        result: dict[int, Folder] = dict()
        pos: int = 0
        try:
            with open(str(self._archive_cache_path), "rb") as arc_file:
                pos = arc_file.tell()
                try:
                    while True:
                        item = self._read_archive_cache_item(load(arc_file))
                        result[item[0]] = item[1]
                except EOFError:
                    pass
        except FileNotFoundError:
            pass
        except RuntimeError as item_error:
            raise RuntimeError(
                'Archive cache "%s" is wrong at position %d. %s'
                % (
                    self._archive_cache_path,
                    pos,
                    item_error,
                ),
            )
        except UnpicklingError as unpickling_error:
            raise RuntimeError(
                'Archive cache "%s" is wrong at position %d. %s'
                % (
                    self._archive_cache_path,
                    pos,
                    unpickling_error,
                ),
            )
        return result

    @staticmethod
    def _read_archive_cache_item(item: Any) -> tuple[int, Folder]:
        if not isinstance(item, tuple):
            raise RuntimeError("Item is not a tuple.")
        try:
            key = item[0]
        except IndexError:
            raise RuntimeError("Item is empty.")
        if not isinstance(key, int):
            raise RuntimeError("Item key is not an int.")
        try:
            value = item[1]
        except IndexError:
            raise RuntimeError("Item has no value.")
        if not isinstance(value, Folder):
            raise RuntimeError("Item value is not a folder.")
        if len(item) > 2:
            raise RuntimeError("Item has more than two fields.")
        return key, value

    def _read_crc_cache(self) -> None:
        try:
            with open(str(self._crc_path), "rb") as crc_file:
                unpack_size: int = calcsize(self._crc_format)
                read_size: int = (1_000_000 // unpack_size) * unpack_size
                read_buffer: bytes = crc_file.read(read_size)
                while read_buffer:
                    for unpack_item in iter_unpack("!QQ", read_buffer):
                        self._crc_cache[unpack_item[0]] = unpack_item[1]
                    read_buffer = crc_file.read(read_size)
        except FileNotFoundError:
            pass

    def _write_archive_cache(self, key: int, folder: Folder) -> None:
        try:
            mkdir(str(self._archive_cache_path.branch))
        except FileExistsError:
            pass
        with open(str(self._archive_cache_path), "ab") as arc_file:
            # noinspection PyTypeChecker
            dump((key, folder), arc_file, HIGHEST_PROTOCOL)

    def _write_crc_cache(self, key: int, crc: int) -> None:
        try:
            mkdir(str(self._crc_path.branch))
        except FileExistsError:
            pass
        with open(str(self._crc_path), "ab") as crc_file:
            crc_file.write(pack(self._crc_format, key, crc))

    def commit(self, no_cleanup: bool = False) -> None:
        try:
            while self._actions:
                result = self._actions.pop(0)[1]()
                self._rollback.append(result[0])
                if result[1]:
                    self._cleanup.append(result[1])
        except BaseException:
            while self._rollback:
                self._rollback.pop()()
            raise
        else:
            self._rollback.clear()
            if no_cleanup:
                return
            while self._cleanup:
                self._cleanup.pop()()
        finally:
            if not no_cleanup:
                if self._temporary_created:
                    rmdir(str(self._temporary_namespace))
                    self._temporary_created = False

    def copy_file(self, src: VirtualPath, dst: VirtualPath) -> None:
        def action() -> _ActionResult:
            self._assert_missing(dst)

            copyfile(str(src), str(dst))

            def rollback() -> None:
                remove(str(dst))

            return rollback, None

        self._actions.append(("copy file from %s to %s" % (src, dst), action))

    def copy_folder(self, src: VirtualPath, dst: VirtualPath, content: Folder) -> None:
        _copy_folder(self, src, dst, content)

    def create_archive(
        self, arc: VirtualPath, dst_src: dict[VirtualPath, VirtualPath]
    ) -> None:
        archive_dir = self._get_temporary_next()
        archive_list = self._get_temporary_next()

        def action() -> _ActionResult:
            if not dst_src:
                raise RuntimeError("Empty archive %s" % arc)

            self._assert_exists(arc.branch)
            self._assert_directory(arc.branch)
            self._assert_missing(arc)

            if arc.extension not in {".7z", ".rar"}:
                raise RuntimeError("Unsupported extension in %s" % arc)

            if arc.lower.basename.endswith(".rar"):
                self.run_command(
                    [
                        "rar",
                        "a",
                        "%s" % arc,
                        "-y",
                        "@%s" % archive_list,
                    ],
                    archive_dir,
                )
            else:
                self.run_command(
                    [
                        "7z",
                        "a",
                        "%s" % arc,
                        "-y",
                        "-bb1",
                        "-scsUTF-8",
                        "-sccUTF-8",
                        "@%s" % archive_list,
                    ],
                    archive_dir,
                )

            def rollback() -> None:
                remove(str(arc))

            return rollback, None

        parents: set[VirtualPath] = set()

        for dst in dst_src.keys():
            parents.update(dst.parents)

        file_list = sorted(map(str, dst_src.keys()))

        self.create_file(archive_list, "\n".join(file_list))
        self.create_folder(archive_dir)
        for par in sorted(parents):
            self.create_folder(archive_dir.join(par))
        for dst, src in dst_src.items():
            self.copy_file(src, archive_dir.join(dst))
        self._actions.append(("create archive %s" % arc, action))
        for dst in sorted(dst_src.keys()):
            self.delete_file(archive_dir.join(dst))
        for par in sorted(parents, reverse=True):
            self.delete_folder(archive_dir.join(par))
        self.delete_folder(archive_dir)
        self.delete_file(archive_list)

    def create_archive_folder(
        self,
        arc: VirtualPath,
        src: VirtualPath,
        dst: VirtualPath,
        content: Folder,
    ) -> None:
        _create_archive_folder(self, arc, src, dst, content)

    def create_file(self, dst: VirtualPath, data: _FileContent) -> None:
        def action() -> _ActionResult:
            parts: Iterable[bytes | str]
            if isinstance(data, bytes) or isinstance(data, str):
                parts = [data]
            else:
                parts = data
            with open(str(dst), "xb") as f:
                for chunk in parts:
                    buffer: bytes
                    if isinstance(chunk, str):
                        buffer = chunk.encode("utf8")
                    else:
                        buffer = chunk
                    f.write(buffer)

            def rollback() -> None:
                remove(str(dst))

            return rollback, None

        self._actions.append(("create file %s" % dst, action))

    def create_folder(self, dst: VirtualPath) -> None:
        def action() -> _ActionResult:
            mkdir(str(dst))

            def rollback() -> None:
                rmdir(str(dst))

            return rollback, None

        self._actions.append(("create folder %s" % dst, action))

    def delete_file(self, src: VirtualPath, skip_missing: bool = False) -> None:
        def action() -> _ActionResult:
            if skip_missing and not exists(str(src)):

                def empty() -> None:
                    pass

                return empty, None

            self._assert_file(src)

            temporary = self._get_temporary_next()
            move(str(src), str(temporary))

            def cleanup() -> None:
                remove(str(temporary))

            def rollback() -> None:
                move(str(temporary), str(src))

            return rollback, cleanup

        self._actions.append(("delete file %s" % src, action))

    def delete_folder(self, src: VirtualPath) -> None:
        def action() -> _ActionResult:
            rmdir(str(src))

            def rollback() -> None:
                mkdir(str(src))

            return rollback, None

        self._actions.append(("delete folder %s" % src, action))

    def delete_folder_content(self, src: VirtualPath, content: Folder) -> None:
        _delete_folder_content(self, src, content)

    def extract_archive(
        self, arc: VirtualPath, src_dst: dict[VirtualPath, VirtualPath]
    ) -> None:
        if not src_dst:
            return

        extract_dir = self._get_temporary_next()
        extract_list = self._get_temporary_next()

        def action() -> _ActionResult:
            self._assert_exists(arc)
            self._assert_file(arc)

            if arc.lower.basename.endswith(".rar"):
                self.run_command(
                    [
                        "unrar",
                        "x",
                        "%s" % arc,
                        "-y",
                        "@%s" % extract_list,
                        "%s" % extract_dir,
                    ]
                )
            else:
                self.run_command(
                    [
                        "7z",
                        "x",
                        "%s" % arc,
                        "-y",
                        "-bb1",
                        "-o%s" % extract_dir,
                        "-scsUTF-8",
                        "-sccUTF-8",
                        "@%s" % extract_list,
                    ]
                )

            def rollback() -> None:
                for src2 in src_dst.keys():
                    remove(str(extract_dir.join(src2)))

            return rollback, None

        parents: set[VirtualPath] = set()

        for src in src_dst.keys():
            parents.update(src.parents)

        self.create_file(extract_list, "\n".join(sorted(map(str, src_dst))))
        self.create_folder(extract_dir)
        for par in sorted(parents):
            self.create_folder(extract_dir.join(par))
        self._actions.append(("extract %s to %s" % (arc, extract_dir), action))
        for src, dst in src_dst.items():
            self.move_file(extract_dir.join(src), dst)
        for par2 in sorted(parents, reverse=True):
            self.delete_folder(extract_dir.join(par2))
        self.delete_folder(extract_dir)
        self.delete_file(extract_list)

    def extract_archive_folder(
        self,
        arc: VirtualPath,
        src: VirtualPath,
        dst: VirtualPath,
        content: Folder,
    ) -> None:
        _extract_archive_folder(self, arc, src, dst, content)

    def load_file(self, src: VirtualPath) -> Generator[bytes]:
        def action() -> Generator[bytes]:
            self._assert_committed()
            self._assert_exists(src)
            self._assert_file(src)

            yield b""

            with open(str(src), "rb") as f:
                buffer: bytes = f.read(1_000_000)
                while buffer:
                    yield buffer
                    buffer = f.read(1_000_000)

        generator = action()

        next(generator)

        return generator

    def move_file(self, src: VirtualPath, dst: VirtualPath) -> None:
        def action() -> _ActionResult:
            self._assert_file(src)
            self._assert_missing(dst)
            move(str(src), str(dst))

            def rollback() -> None:
                move(str(dst), str(src))

            return rollback, None

        self._actions.append(("move file %s to %s" % (src, dst), action))

    def move_folder(self, src: VirtualPath, dst: VirtualPath) -> None:
        def action() -> _ActionResult:
            self._assert_directory(src)
            self._assert_missing(dst)
            self._assert_exists(dst.branch)
            move(str(src), str(dst))

            def rollback() -> None:
                move(str(dst), str(src))

            return rollback, None

        self._actions.append(("move folder %s to %s" % (src, dst), action))

    def move_folder_content(
        self,
        src: VirtualPath,
        dst: VirtualPath,
        content: Folder,
    ) -> None:
        _move_folder_content(self, src, dst, content)

    @staticmethod
    def run_command(
        command: list[str],
        working_dir: VirtualPath | None = None,
    ) -> list[str]:
        program = command[0]

        # noinspection PyDeprecation
        executable = which(program)

        if executable is None:
            raise RuntimeError("Not found program %s." % program)

        command[0] = executable

        process = Popen(
            command,
            cwd=None if working_dir is None else str(working_dir),
            stdin=DEVNULL,
            stdout=PIPE,
            stderr=PIPE,
            encoding="utf8",
        )

        stdout, stderr = process.communicate()

        if (process.returncode != 0) or stderr:
            errors = [e.strip() for e in stderr.splitlines() if e.strip()]
            raise RuntimeError(
                "Failed command %s with return code %u. %s"
                % (
                    dumps(command),
                    process.returncode,
                    " ".join(errors)[:99],
                )
            )

        return [line.strip() for line in stdout.strip().splitlines()]

    def save_file(self, dst: VirtualPath, data: _FileContent) -> None:
        tmp = dst.branch.append("%s.tmp" % dst.basename)
        self.create_file(tmp, data)
        self.delete_file(dst, skip_missing=True)
        self.move_file(tmp, dst)

    def scan_archive(self, arc: VirtualPath) -> Folder:
        self._assert_committed()
        self._assert_exists(arc)
        self._assert_file(arc)

        info = stat(str(arc))
        crc = self._get_crc(arc, info.st_size, info.st_mtime_ns)
        cache_key = self._get_archive_cache_key(crc, info.st_size)

        try:
            return self._archive_cache[cache_key]
        except KeyError:
            pass

        index: dict[VirtualPath, FolderData] = dict()
        index[VirtualPath()] = FolderData()
        parsed: list[dict[str, str]] = list()
        attributes: dict[str, str] = dict()

        for line in self.run_command(
            [
                "7z",
                "-ba",
                "-slt",
                "l",
                "-sccUTF-8",
                str(arc),
            ]
        ):
            if not line:
                parsed.append(attributes.copy())
                attributes.clear()
                continue
            parts = line.split("=", 1)
            attributes[parts[0].strip()] = parts[1].strip()
        parsed.append(attributes)

        for item in parsed:
            file = VirtualPath(item["Path"])
            if "D" in item["Attributes"]:
                for folder_parent in file.parents:
                    index.setdefault(folder_parent, FolderData())
                    index[folder_parent.branch].folders.setdefault(
                        folder_parent.leaf,
                        index[folder_parent],
                    )
                index.setdefault(file, FolderData())
                index[file.branch].folders.setdefault(file.leaf, index[file])
            else:
                crc = int(item.get("CRC", "0") or "0", 16)
                size = int(item["Size"])
                date = datetime.fromisoformat(item["Modified"] or "20010101")
                time = floor(date.timestamp())
                node = File(crc, size, time)
                for file_parent in file.parents:
                    index.setdefault(file_parent, FolderData())
                    index[file_parent.branch].folders.setdefault(
                        file_parent.leaf,
                        index[file_parent],
                    )
                index[file.branch].files[file.leaf] = node

        result = Folder.create_from_folder_data(index[VirtualPath()])

        self._write_archive_cache(cache_key, result)
        self._archive_cache[cache_key] = result

        return result

    def scan_file(self, src: VirtualPath) -> File:
        self._assert_committed()

        info = stat(str(src))

        return File(
            self._get_crc(src, info.st_size, info.st_mtime_ns),
            info.st_size,
            info.st_mtime_ns,
        )

    def scan_folder(self, src: VirtualPath) -> Folder:
        self._assert_committed()

        to_scan: list[VirtualPath] = list()
        to_scan.append(src)

        index: dict[VirtualPath, FolderData] = dict()
        index[src] = FolderData()

        while to_scan:
            cur = to_scan.pop(0)
            with scandir(str(cur)) as it:
                for entry in it:
                    name = VirtualPath(entry.name)
                    child = cur.join(name)
                    if entry.is_dir():
                        index[child] = FolderData()
                        index[cur].folders[name] = index[child]
                        to_scan.append(child)
                    else:
                        info = entry.stat()
                        index[cur].files[name] = File(
                            self._get_crc(
                                child,
                                info.st_size,
                                info.st_mtime_ns,
                            ),
                            info.st_size,
                            info.st_mtime_ns,
                        )

        return Folder.create_from_folder_data(index[src])

    @property
    def temporary(self) -> VirtualPath:
        return self._temporary

    @temporary.setter
    def temporary(self, value: VirtualPath) -> None:
        self._assert_committed()

        if value is self._temporary:
            return

        self._temporary = value
        self._temporary_created = False
        self._temporary_namespace = VirtualPath()
        self._temporary_number = 0
