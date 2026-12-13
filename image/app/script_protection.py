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


def prepare(url, destination, download, verify=None, *, helper=False, run_dir=None):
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
                result = source
            result.chmod(0o600 if helper else 0o700)
            if run_dir:
                # Hold an inode reference across timeout/SIGKILL of the child.
                # link() refuses any existing destination, including symlinks.
                marker = Path(run_dir) / "main"
                os.link(result, marker)
                os.link(marker, output)
            else:
                result.replace(output)
            return str(output)
    except (OSError, SyntaxError, ValueError, RecursionError, py_compile.PyCompileError):
        # Syntax errors can contain proprietary source lines.
        raise ProtectionError("Could not prepare downloaded Python file") from None


def cleanup(folder, output):
    """Only unlink the original inode, never a replacement or symlink."""
    if not folder:
        return
    directory = Path(folder)
    marker = directory / "main"
    try:
        if directory.is_symlink() or not directory.name.startswith(".worker-run-"):
            return
        if marker.is_file() and not marker.is_symlink() and output is not None:
            try:
                if not output.is_symlink() and output.samefile(marker):
                    output.unlink()
            except FileNotFoundError:
                pass
        marker.unlink(missing_ok=True)
        directory.rmdir()
    except OSError:
        print("[worker] WARNING: could not remove downloaded script")


if __name__ == "__main__":
    import sys
    from script_downloader import get_filename_from_url

    name = get_filename_from_url(os.environ["SCRIPT_URL"])
    cleanup(sys.argv[1], Path("/tmp") / artifact_name(name))
