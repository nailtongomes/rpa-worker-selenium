"""Optional packaging of downloaded Python files. This is not encryption."""
import ast
import os
from pathlib import Path
import py_compile
from tempfile import TemporaryDirectory


class ProtectionError(Exception):
    """No usable protected artifact was produced."""


class HashMismatch(Exception):
    """The original download failed integrity verification."""


def mode() -> str:
    """Read the container setting, never a standby task override."""
    value = os.getenv("SCRIPT_PROTECTION", "off")
    if value not in ("off", "minify", "compiled"):
        raise ProtectionError("SCRIPT_PROTECTION must be off, minify or compiled")
    return value


def artifact_name(name: str) -> str:
    """Use the same filename in the downloader and launcher."""
    return name + "c" if mode() == "compiled" else name


def prepare(url, destination, download, verify=None, *, helper=False):
    """Stage privately, verify the original, then atomically publish the artifact."""
    target = Path(destination)
    selected = mode()
    output = target.with_name(artifact_name(target.name))
    if helper and selected == "compiled" and target.exists():
        raise ProtectionError("Existing Python source would shadow compiled helper")
    try:
        with TemporaryDirectory(dir=target.parent) as folder:
            source = Path(folder) / "original.py"
            if not download(url, source):
                return None
            if verify and not verify(source):
                raise HashMismatch
            result = Path(folder) / "artifact"
            if selected == "compiled":
                py_compile.compile(str(source), cfile=str(result), dfile=str(target), doraise=True)
            elif selected == "minify":
                original = ast.parse(source.read_bytes())
                data = (ast.unparse(original) + "\n").encode("utf-8")
                if ast.dump(ast.parse(data)) != ast.dump(original):
                    raise ProtectionError("Minification changed the syntax tree")
                compile(data, str(target), "exec")
                result.write_bytes(data)
            else:
                raise ProtectionError("Expected a protection mode")
            result.chmod(0o600 if helper else 0o700)
            result.replace(output)
            return str(output)
    except (OSError, SyntaxError, ValueError, RecursionError, py_compile.PyCompileError):
        # Syntax errors can contain proprietary source lines.
        raise ProtectionError("Could not prepare downloaded Python file") from None
