#!/usr/bin/env python3
"""Give a Windows x86_64 CGDB/GDB bundle private DLL assemblies.

Run with Windows Python against a disposable package staging directory. This
changes application manifests, not application code or the system registry.
"""
import argparse
import ctypes
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import struct
import tempfile
import xml.etree.ElementTree as ET
from xml.sax.saxutils import quoteattr


ASM = "urn:schemas-microsoft-com:asm.v1"
IDENTITY = {"type": "win32", "version": "1.0.0.0",
            "processorArchitecture": "amd64"}
ASSEMBLIES = ("cgdb.native", "cgdb.msys")
ENTRYPOINTS = {"gdb.exe": "cgdb.native", "cgdb.exe": "cgdb.msys",
               "cgdb-console-host.exe": "cgdb.native",
               "gdb-python.exe": "cgdb.native"}


def identity_xml(name):
    attributes = dict(IDENTITY, name=name)
    return "<assemblyIdentity " + " ".join(
        key + "=" + quoteattr(value) for key, value in attributes.items()) + " />"


def parse_manifest(data):
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        text = data.decode("utf-16").rstrip("\0")
    else:
        text = data.decode("utf-8-sig").rstrip("\0")
    root = ET.fromstring(text)
    if root.tag != "{" + ASM + "}assembly":
        raise ValueError("Expected an assembly manifest in the Win32 namespace")
    return text, root


def check_identity(element, name):
    required = dict(IDENTITY, name=name)
    if element is None or any(element.get(key, "").lower() != value.lower()
                              for key, value in required.items()):
        raise ValueError("Conflicting assembly identity: " + name)
    # These are unsigned, language-neutral private assemblies.
    if element.get("publicKeyToken") or element.get("language") not in (None, "*"):
        raise ValueError("Unexpected private assembly token/language: " + name)


def add_dependency(data, name):
    """Preserve existing manifest text and settings; append one dependency."""
    text, root = parse_manifest(data)
    tag = "{" + ASM + "}"
    matches = [node for node in root.findall(
        tag + "dependency/" + tag + "dependentAssembly/" + tag + "assemblyIdentity")
        if node.get("name", "").lower() == name.lower()]
    if matches:
        if len(matches) != 1:
            raise ValueError("Duplicate assembly dependency: " + name)
        check_identity(matches[0], name)
        return data
    # Do not reserialize the existing XML: preserve all compatibility, trust,
    # Windows settings and unrelated dependencies, including unknown elements.
    closing = re.search(r"</(?:[A-Za-z_][\w.-]*:)?assembly\s*>\s*$", text)
    if closing is None:
        raise ValueError("Cannot locate application manifest closing element")
    dependency = ('<dependency xmlns="' + ASM + '"><dependentAssembly>'
                  + identity_xml(name) + '</dependentAssembly></dependency>\n')
    updated = text[:closing.start()] + dependency + text[closing.start():]
    # Resource encoding is UTF-8; keep its XML declaration consistent.
    updated = re.sub(r'(encoding\s*=\s*[\'"])UTF-16(?:LE|BE)?([\'"])',
                     r'\1UTF-8\2', updated, flags=re.IGNORECASE)
    encoded = updated.encode("utf-8")
    parse_manifest(encoded)
    return encoded


class Resources:
    """Read manifests without loading or executing any target code."""
    def __init__(self):
        self.api = ctypes.WinDLL("kernel32", use_last_error=True)
        self.callback_type = ctypes.WINFUNCTYPE(
            ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p,
            ctypes.c_ushort, ctypes.c_ssize_t)
        signatures = {
            "LoadLibraryExW": ([ctypes.c_wchar_p, ctypes.c_void_p, ctypes.c_ulong], ctypes.c_void_p),
            "FindResourceExW": ([ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_ushort], ctypes.c_void_p),
            "SizeofResource": ([ctypes.c_void_p, ctypes.c_void_p], ctypes.c_ulong),
            "LoadResource": ([ctypes.c_void_p, ctypes.c_void_p], ctypes.c_void_p),
            "LockResource": ([ctypes.c_void_p], ctypes.c_void_p),
            "FreeLibrary": ([ctypes.c_void_p], ctypes.c_int),
            "EnumResourceLanguagesW": ([ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p,
                                         self.callback_type, ctypes.c_ssize_t], ctypes.c_int),
            "BeginUpdateResourceW": ([ctypes.c_wchar_p, ctypes.c_int], ctypes.c_void_p),
            "UpdateResourceW": ([ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p,
                                 ctypes.c_ushort, ctypes.c_void_p, ctypes.c_ulong], ctypes.c_int),
            "EndUpdateResourceW": ([ctypes.c_void_p, ctypes.c_int], ctypes.c_int),
        }
        for name, (arguments, result) in signatures.items():
            function = getattr(self.api, name)
            function.argtypes, function.restype = arguments, result

    @staticmethod
    def checked(value):
        if not value:
            raise ctypes.WinError(ctypes.get_last_error())
        return value

    def read(self, path):
        # LOAD_LIBRARY_AS_DATAFILE | LOAD_LIBRARY_AS_IMAGE_RESOURCE.
        module = self.checked(self.api.LoadLibraryExW(str(path), None, 0x22))
        try:
            languages = []
            def collect(module, kind, name, language, parameter):
                languages.append(language)
                return 1
            callback = self.callback_type(collect)
            self.checked(self.api.EnumResourceLanguagesW(module, 24, 1, callback, 0))
            manifests = {}
            for language in languages:
                resource = self.checked(self.api.FindResourceExW(module, 24, 1, language))
                size = self.checked(self.api.SizeofResource(module, resource))
                handle = self.checked(self.api.LoadResource(module, resource))
                data = self.checked(self.api.LockResource(handle))
                manifests[language] = ctypes.string_at(data, size)
            return manifests
        finally:
            self.api.FreeLibrary(module)

    def write(self, path, manifests):
        handle = self.checked(self.api.BeginUpdateResourceW(str(path), False))
        try:
            for language, data in manifests.items():
                buffer = ctypes.create_string_buffer(data)
                self.checked(self.api.UpdateResourceW(
                    handle, 24, 1, language, buffer, len(data)))
        except BaseException:
            self.api.EndUpdateResourceW(handle, True)
            raise
        self.checked(self.api.EndUpdateResourceW(handle, False))


def hash_file(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").digest()


def check_pe(path):
    with path.open("rb") as stream:
        header = stream.read(64)
        if len(header) != 64 or header[:2] != b"MZ":
            raise ValueError("Not a PE image: " + path.name)
        stream.seek(struct.unpack_from("<I", header, 60)[0])
        pe = stream.read(6)
        if pe != b"PE\0\0\x64\x86":
            raise ValueError("Expected an x86_64 PE image: " + path.name)


def package_private_dlls(bundle):
    bundle = bundle.resolve(strict=True)
    bindir = bundle / "bin"

    def within(path):
        resolved = path.resolve()
        if not resolved.is_relative_to(bundle) or path.is_symlink():
            raise ValueError("Package path escapes staging directory: " + path.name)
        return path

    within(bindir)
    if not bindir.is_dir():
        raise ValueError("Bundle must contain bin/")
    if (bindir / "python.exe").exists():
        raise ValueError("Rename the bundled interpreter to gdb-python.exe first; "
                         "the public bin directory must not shadow the host python command")
    # Never privatize or ship the host's MSYS runtime with this bundle.
    if any(p.name.lower() == "msys-2.0.dll" for p in bindir.rglob("*")):
        raise ValueError("Remove the bundled msys-2.0.dll; the host provides it")

    files = {name: {} for name in ASSEMBLIES}
    moves = []
    for name in ASSEMBLIES:
        folder = within(bindir / name)
        if folder.exists() and not folder.is_dir():
            raise ValueError("Assembly path is not a directory: " + name)
        manifest = within(folder / (name + ".manifest"))
        if manifest.exists():
            _, tree = parse_manifest(manifest.read_bytes())
            check_identity(tree.find("{" + ASM + "}assemblyIdentity"), name)
        if folder.is_dir():
            for dll in sorted(folder.iterdir()):
                within(dll)
                if dll.name == name + ".manifest":
                    continue
                if not dll.is_file() or dll.suffix.lower() != ".dll":
                    raise ValueError("Unexpected file in private assembly: " + dll.name)
                expected = "cgdb.msys" if dll.name.lower().startswith("msys-") else "cgdb.native"
                if expected != name:
                    raise ValueError("DLL in wrong assembly: " + dll.name)
                check_pe(dll)
                files[name][dll.name.lower()] = dll
    for dll in sorted(bindir.iterdir()):
        if dll.suffix.lower() != ".dll":
            continue
        within(dll)
        check_pe(dll)
        name = "cgdb.msys" if dll.name.lower().startswith("msys-") else "cgdb.native"
        destination = within(bindir / name / dll.name)
        existing = files[name].get(dll.name.lower())
        if existing is not None and hash_file(existing) != hash_file(dll):
            raise ValueError("Conflicting DLL already in private assembly: " + dll.name)
        files[name][dll.name.lower()] = destination
        moves.append((dll, destination))
    if any(not group for group in files.values()):
        raise ValueError("Expected both native and MSYS DLLs in the staged bundle")

    resources = Resources()
    updates = []
    for filename, assembly in ENTRYPOINTS.items():
        executable = within(bindir / filename)
        if not executable.exists() and filename == "gdb-python.exe":
            continue
        check_pe(executable)
        original = resources.read(executable)
        updated = {language: add_dependency(data, assembly)
                   for language, data in original.items()}
        if updated != original:
            updates.append((executable, updated))

    # Complete validation and resource edits on temporary EXE copies before
    # moving any DLL. Re-running also completes an interrupted packaging pass.
    with tempfile.TemporaryDirectory(prefix=".private-dlls-", dir=bundle) as temporary:
        staged = []
        for executable, manifests in updates:
            copy = Path(temporary) / executable.name
            shutil.copy2(executable, copy)
            resources.write(copy, manifests)
            if resources.read(copy) != manifests:
                raise ValueError("Manifest update verification failed: " + executable.name)
            staged.append((copy, executable))
        for name, group in files.items():
            folder = bindir / name
            folder.mkdir(exist_ok=True)
            manifest = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
                        '<assembly xmlns="' + ASM + '" manifestVersion="1.0">\n'
                        + identity_xml(name) + '\n'
                        + ''.join('<file name=' + quoteattr(p.name) + ' />\n'
                                  for _, p in sorted(group.items())) + '</assembly>\n')
            pending = Path(temporary) / (name + ".manifest")
            pending.write_text(manifest, encoding="utf-8", newline="\n")
            for source, destination in moves:
                if destination.parent != folder:
                    continue
                if destination.exists():
                    source.unlink()  # Identical content was checked above.
                else:
                    source.replace(destination)
            pending.replace(folder / pending.name)
        for copy, executable in staged:
            copy.replace(executable)
    return {"assemblies": {name: len(group) for name, group in files.items()},
            "executables_updated": [p.name for p, _ in updates],
            "dlls_removed_from_public_bin": len(moves)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("bundle", type=Path, help="Disposable bundle root containing bin/")
    args = parser.parse_args()
    if os.name != "nt":
        parser.error("Run this packaging tool with Windows Python 3.11 or newer")
    try:
        print(json.dumps(package_private_dlls(args.bundle), sort_keys=True))
    except (OSError, ValueError, ET.ParseError) as error:
        parser.exit(1, "Private DLL packaging failed: " + str(error) + "\n")


if __name__ == "__main__":
    main()
