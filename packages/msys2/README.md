# Private DLL packaging for MSYS2 CGDB and native GDB

`private-dlls.py` packages the dependencies of a Windows x86_64 bundle as private
Windows side-by-side assemblies. The application entrypoints remain the real
`cgdb.exe` and `gdb.exe`; no executable wrapper or runtime shell script is added.

This keeps library names such as `libexpat-1.dll` out of the public command
directory. Adding `bin` to `PATH` then exposes the commands without making their
DLLs candidates for unrelated applications that search `PATH`.

## Prepare a staging copy

Build and install the applications into a disposable bundle directory:

```text
bundle/
  bin/
    cgdb.exe
    cgdb-console-host.exe
    gdb.exe
    gdb-python.exe         (optional standalone interpreter)
    *.dll                 (native and MSYS dependencies)
  lib/python3.14/
  share/cgdb/
  share/gdb/
  share/terminfo/
```

The binaries must already support locating their resources relative to this
installation. In particular, the bundled GDB/Python configuration must agree
with the interpreter name `gdb-python.exe` if a standalone interpreter is
included. The tool does not rename interpreters, edit GDB configuration, or
change any program's code. Do not include `bin/python.exe`: adding this bundle
to `PATH` should not replace the user's normal `python` command.

Do not bundle `msys-2.0.dll`. CGDB uses the runtime supplied by the existing
MSYS2 installation. GDB remains a native UCRT64 executable.

Use Windows Python 3.11 or newer to process the staging copy:

```powershell
python .\packages\msys2\private-dlls.py D:\staging\bundle
```

The input path may contain spaces and does not depend on the current directory.
The tool uses Windows resource APIs to read and update the embedded application
manifest; it does not execute the packaged binaries. Existing manifest settings
and unrelated dependencies are preserved. Manifest updates are made to temporary
copies before DLLs are moved. Conflicting DLL contents or assembly identities
cause an error. Re-running an already processed bundle is supported; existing
dependencies are not appended again.

Run this step after compiling/stripping the release binaries and before creating
file hashes or signing the final executables. Updating an embedded manifest
changes the executable bytes and invalidates an earlier Authenticode signature.
Keep original build outputs separate from package staging.

## Resulting layout

```text
bundle/bin/
  cgdb.exe
  cgdb-console-host.exe
  gdb.exe
  gdb-python.exe
  cgdb.native/
    cgdb.native.manifest
    libpython3.14.dll
    libexpat-1.dll
    ...
  cgdb.msys/
    cgdb.msys.manifest
    msys-readline8.dll
    ...
```

GDB, its console helper, and the optional private Python interpreter reference
`cgdb.native`. CGDB references `cgdb.msys`. Each assembly manifest describes the
DLLs installed in its own subdirectory. These private assemblies require no
registration, administrator rights, changes to the registry, or machine-wide
DLL search settings.

Only add `bundle/bin` to `PATH`. **Do not add `cgdb.native` or `cgdb.msys` to
`PATH`** or copy their DLLs back into `bin` or a system directory. Keep the
manifests, private DLL directories, and application resources with the binaries
when moving the bundle. To upgrade from a layout with DLLs directly in `bin`,
extract into a new directory instead of overlaying the old installation.

## Verify the packaged result

Run validation on the packaged binaries, not just the original build outputs:

- Put only the public `bin` first in a test process's `PATH`; keep the system
  environment unchanged. Confirm `cgdb` and `gdb` are found there.
- Check native GDB/Python initialization and extension modules such as `ssl`,
  `sqlite3`, `ctypes`, and the compression modules. Inspect loaded DLL paths to
  confirm the private assembly locations are used.
- Test an application that depends on a conflicting same-name DLL in another
  `PATH` directory. It must work both directly and under GDB/CGDB.
- Exercise PowerShell GDB input, breakpoints, stepping, Ctrl-C, and TUI, plus
  CGDB native-debugger integration and MSYS suspend/fg.
- Repeat after relocating the full bundle to a directory containing spaces.
- Generate package hashes only after this step and scan distributed files for
  private build paths or other release-specific metadata.

Private assembly configuration belongs to each executable. It does not require
changing the environment inherited by the debuggee. Keep the conflicting-DLL
test as a regression to verify that the debugger's own dependencies do not
change the application's DLL selection.

Microsoft documentation:

- [Private assemblies](https://learn.microsoft.com/en-us/windows/win32/sbscs/about-private-assemblies-)
- [Assembly searching sequence](https://learn.microsoft.com/en-us/windows/win32/sbscs/assembly-searching-sequence)
- [Application manifests](https://learn.microsoft.com/en-us/windows/win32/sbscs/application-manifests)
