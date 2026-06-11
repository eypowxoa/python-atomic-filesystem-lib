# Atomic Filesystem Lib

Library for scheduling and commiting filesystem operations.

Usage:

```python
from atomic_filesystem_lib import MemoryFilesystem
from virtual_path_lib import VirtualPath

fs = MemoryFilesystem()
fs.create_folder(VirtualPath('a'))
fs.create_file(VirtualPath('a/1'), '1')
fs.create_file(VirtualPath('a/2'), '2')
fs.commit()
folder = fs.scan_folder(VirtualPath('a'))
print(folder.search('1').single.file)
```
