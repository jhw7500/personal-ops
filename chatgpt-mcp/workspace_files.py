"""Policy-aware implementations of the six ordinary source file tools."""

from __future__ import annotations

from collections import Counter
import fnmatch
import multiprocessing
import os
from pathlib import Path
import re
import stat

import pathspec

from workspace_paths import WorkspaceError, is_sensitive, open_directory, read_file, write_file


MAX_FILES = 5000
MAX_RESULTS = 2000
MAX_GLOB_ALTERNATIVES = 256
MAX_FILE_BYTES = 1024 * 1024
MAX_ANSWER_CHARS = 65536
REGEX_START_TIMEOUT = 2.0
REGEX_MATCH_TIMEOUT = 0.25
_DIRECTORY_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
_CODE_SUFFIXES = frozenset({
    ".c", ".cc", ".cpp", ".css", ".go", ".h", ".hpp", ".html", ".java",
    ".js", ".jsx", ".json", ".kt", ".mjs", ".py", ".rb", ".rs", ".sh",
    ".sql", ".swift", ".toml", ".ts", ".tsx", ".xml", ".yaml", ".yml",
})


def _compile_regex(pattern):
    if (not isinstance(pattern, str) or not 0 < len(pattern) <= 256
            or re.search(r"\\[1-9]|\(\?", pattern)
            or re.search(r"\([^)]*[*+?{][^)]*\)\s*(?:[*+?]|\{)", pattern)
            or len(re.findall(r"[*+?]|\{\d", pattern)) > 8):
        raise WorkspaceError("WORKSPACE_PATTERN_INVALID")
    try:
        return re.compile(pattern)
    except re.error:
        raise WorkspaceError("WORKSPACE_PATTERN_INVALID") from None


def _expand_glob(glob):
    """Expand {a,b} and let "**/" match no directory, as the tool catalog promises."""
    pending = [re.sub(r"(?:^|(?<=[/{,]))\*\*/", "{**/,}", glob)]
    expanded = []
    while pending:
        pattern = pending.pop()
        brace = re.search(r"\{([^{}]*)\}", pattern)
        if brace is None:
            expanded.append(pattern)
        else:
            pending.extend(pattern[:brace.start()] + option + pattern[brace.end():]
                           for option in brace.group(1).split(","))
        if len(expanded) + len(pending) > MAX_GLOB_ALTERNATIVES:
            raise WorkspaceError("WORKSPACE_GLOB_INVALID")
    return expanded


def _matches(value, patterns):
    return any(fnmatch.fnmatchcase(value, pattern) for pattern in patterns)


def _regex_worker(connection, pattern):
    try:
        expression = re.compile(pattern)
        connection.send(("ready", None))
        while True:
            request = connection.recv()
            if request is None:
                return
            operation, text, replacement, multiple = request
            if operation == "search":
                matches = []
                for index, line in enumerate(text.splitlines()):
                    if expression.search(line):
                        matches.append(index)
                        if len(matches) > MAX_RESULTS:
                            break
                connection.send(("ok", matches))
            elif operation == "replace":
                count = sum(1 for _, _ in zip(expression.finditer(text), range(2)))
                updated = expression.sub(
                    replacement, text, count=0 if multiple else 1,
                ) if count else text
                connection.send(("ok", (count, updated)))
            else:
                connection.send(("failed", None))
    except re.error:
        try:
            connection.send(("invalid", None))
        except (BrokenPipeError, EOFError, OSError):
            pass
    except (BrokenPipeError, EOFError, OSError):
        pass
    except BaseException:
        try:
            connection.send(("failed", None))
        except (BrokenPipeError, EOFError, OSError):
            pass
    finally:
        connection.close()


class _RegexSession:
    def __init__(self, pattern):
        self.pattern = pattern
        self.connection = None
        self.process = None

    def _receive(self, timeout):
        if not self.connection.poll(timeout):
            self._stop()
            raise WorkspaceError("WORKSPACE_PATTERN_TIMEOUT")
        try:
            status, payload = self.connection.recv()
        except (EOFError, OSError):
            self._stop()
            raise WorkspaceError("WORKSPACE_PATTERN_FAILED") from None
        if status == "invalid":
            raise WorkspaceError("WORKSPACE_PATTERN_INVALID")
        if status != "ok" and status != "ready":
            raise WorkspaceError("WORKSPACE_PATTERN_FAILED")
        return payload

    def __enter__(self):
        context = multiprocessing.get_context("spawn")
        parent, child = context.Pipe()
        self.connection = parent
        self.process = context.Process(
            target=_regex_worker, args=(child, self.pattern), daemon=True,
        )
        self.process.start()
        child.close()
        self._receive(REGEX_START_TIMEOUT)
        return self

    def request(self, operation, text, replacement=None, multiple=False):
        try:
            self.connection.send((operation, text, replacement, multiple))
        except (BrokenPipeError, EOFError, OSError):
            self._stop()
            raise WorkspaceError("WORKSPACE_PATTERN_FAILED") from None
        return self._receive(REGEX_MATCH_TIMEOUT)

    def _stop(self):
        if self.process is not None and self.process.is_alive():
            self.process.terminate()
            self.process.join(0.2)
            if self.process.is_alive():
                self.process.kill()
                self.process.join()

    def __exit__(self, *_):
        if self.connection is not None:
            if self.process is not None and self.process.is_alive():
                try:
                    self.connection.send(None)
                except (BrokenPipeError, EOFError, OSError):
                    pass
                self.process.join(0.2)
            self._stop()
            self.connection.close()
        if self.process is not None:
            self.process.close()


def _ignore_spec(root: Path, directory: str):
    relative = f"{directory}/.gitignore" if directory else ".gitignore"
    try:
        data = read_file(root, relative, max_bytes=65536).data.decode("utf-8")
    except WorkspaceError as exc:
        if exc.code == "FILE_NOT_FOUND":
            return None
        raise
    except UnicodeError:
        raise WorkspaceError("WORKSPACE_IGNORE_INVALID") from None
    try:
        return pathspec.GitIgnoreSpec.from_lines(data.splitlines())
    except (TypeError, ValueError, RecursionError):
        raise WorkspaceError("WORKSPACE_IGNORE_INVALID") from None


def is_ignored(root: Path, relative_path: str, *, is_directory=False) -> bool:
    """Evaluate root and nested gitignore files without invoking Git."""
    if not isinstance(relative_path, str) or relative_path in ("", "."):
        return False
    if type(is_directory) is not bool:
        return True
    parts = relative_path.split("/")
    if any(part in ("", ".", "..") for part in parts):
        return True
    loaded = []

    def decision(path):
        ignored = False
        for directory, spec in loaded:
            prefix = directory + "/" if directory else ""
            if prefix and not path.startswith(prefix):
                continue
            result = spec.check_file(path[len(prefix):])
            if result.include is not None:
                ignored = bool(result.include)
        return ignored

    try:
        for depth in range(len(parts)):
            directory = "/".join(parts[:depth])
            if depth and decision(directory + "/"):
                return True
            spec = _ignore_spec(Path(root), directory)
            if spec is not None:
                loaded.append((directory, spec))
        query = relative_path + "/" if is_directory else relative_path
        return decision(query)
    except WorkspaceError:
        return True


class WorkspaceFiles:
    def __init__(self, tools):
        self.tools = tools

    @staticmethod
    def _result(payload, *, error=False):
        from workspace_tools import result
        return result(payload, error=error)

    def _registered(self, snapshot, project, relative):
        try:
            self.tools.policy.artifact_rule(snapshot, project, relative)
            return True
        except WorkspaceError as exc:
            if exc.code == "ARTIFACT_NOT_REGISTERED":
                return False
            raise

    def _source(self, snapshot, project, relative, operation):
        target = self.tools.policy.check(project, relative, operation, snapshot=snapshot)
        self.tools.check_permanent(target, snapshot)
        if relative != "." and (is_ignored(
                self.tools.projects[project], relative, is_directory=operation == "list")
                                or self._registered(snapshot, project, relative)):
            raise WorkspaceError("WORKSPACE_SOURCE_EXCLUDED")
        return target

    def _walk(self, snapshot, project, relative, *, recursive=True,
              include_directories=False):
        """Return rows, the count of unreadable entries by code, and whether rows are partial."""
        root = Path(self.tools.projects[project])
        target = self._source(snapshot, project, relative, "list")
        root_fd = open_directory(target)
        rows, skipped, truncated = [], Counter(), False

        def add(row):
            if len(rows) >= MAX_FILES:
                raise WorkspaceError("WORKSPACE_FILE_LIMIT")
            rows.append(row)

        def visit(fd, prefix):
            for entry in sorted(os.scandir(fd), key=lambda item: item.name):
                display = f"{prefix}/{entry.name}" if prefix else entry.name
                full_relative = display if relative == "." else f"{relative}/{display}"
                if is_sensitive(full_relative):
                    continue
                try:
                    info = entry.stat(follow_symlinks=False)
                    is_directory = stat.S_ISDIR(info.st_mode)
                    if is_ignored(root, full_relative, is_directory=is_directory):
                        continue
                    try:
                        self.tools.check_permanent(root / full_relative, snapshot)
                    except WorkspaceError as exc:
                        if exc.code == "PROTECTED_PATH":
                            continue
                        raise
                    if self._registered(snapshot, project, full_relative):
                        continue
                except OSError:
                    skipped["WORKSPACE_SOURCE_UNAVAILABLE"] += 1
                    continue
                if stat.S_ISREG(info.st_mode) and info.st_nlink == 1:
                    add({"path": full_relative, "size": info.st_size,
                         "mode": stat.S_IMODE(info.st_mode), "type": "file"})
                elif stat.S_ISDIR(info.st_mode):
                    if include_directories:
                        add({"path": full_relative, "size": info.st_size,
                             "mode": stat.S_IMODE(info.st_mode), "type": "directory"})
                    if not recursive:
                        continue
                    try:
                        child = os.open(entry.name, _DIRECTORY_FLAGS, dir_fd=fd)
                        try:
                            visit(child, display)
                        finally:
                            os.close(child)
                    except OSError:
                        skipped["WORKSPACE_SOURCE_UNAVAILABLE"] += 1

        try:
            visit(root_fd, "")
        except OSError:
            raise WorkspaceError("WORKSPACE_SOURCE_UNAVAILABLE") from None
        except WorkspaceError as exc:
            if exc.code != "WORKSPACE_FILE_LIMIT":
                raise
            truncated = True
        finally:
            os.close(root_fd)
        return rows, skipped, truncated

    @staticmethod
    def _tree(args):
        value = args.get("relative_path", ".")
        return "." if value == "" else value

    @staticmethod
    def _text(file):
        try:
            return file.data.decode("utf-8")
        except UnicodeError:
            raise WorkspaceError("WORKSPACE_BINARY_FILE") from None

    @staticmethod
    def _answer_limit(args):
        value = args.get("max_answer_chars", -1)
        if type(value) is not int or value != -1 and value < 1:
            raise WorkspaceError("WORKSPACE_ARGUMENTS_INVALID")
        return MAX_ANSWER_CHARS if value == -1 else min(value, MAX_ANSWER_CHARS)

    def _read(self, snapshot, project, args):
        relative = args.get("relative_path")
        target = self._source(snapshot, project, relative, "read")
        file = read_file(target.parent, target.name, max_bytes=MAX_FILE_BYTES)
        text = self._text(file)
        lines = text.splitlines(keepends=True)
        start = args.get("start_line", 0)
        end = args.get("end_line")
        if (type(start) is not int or start < 0
                or end is not None and (type(end) is not int or end < start)):
            raise WorkspaceError("WORKSPACE_ARGUMENTS_INVALID")
        selected = "".join(lines[start:None if end is None else end + 1])
        limit = self._answer_limit(args)
        return {"status": "ok", "project": project, "path": relative,
                "content": selected[:limit], "truncated": len(selected) > limit,
                "sha256": file.sha256, "size": file.size, "mode": file.mode}

    def _list(self, snapshot, project, args):
        relative = self._tree(args)
        if type(args.get("recursive", False)) is not bool:
            raise WorkspaceError("WORKSPACE_ARGUMENTS_INVALID")
        rows, skipped, truncated = self._walk(
            snapshot, project, relative, recursive=args.get("recursive", False),
            include_directories=True)
        budget = self._answer_limit(args)
        visible = []
        for row in rows:
            cost = len(row["path"]) + 32
            if cost > budget:
                break
            visible.append(row)
            budget -= cost
        return {"status": "ok", "project": project, "path": relative, "entries": visible,
                "file_count": len(visible), "skipped": skipped,
                "truncated": truncated or len(visible) < len(rows)}

    def _find(self, snapshot, project, args):
        mask = args.get("file_mask")
        if not isinstance(mask, str) or not 0 < len(mask) <= 256:
            raise WorkspaceError("WORKSPACE_ARGUMENTS_INVALID")
        masks = _expand_glob(mask)
        rows, skipped, truncated = self._walk(snapshot, project, self._tree(args))
        # A mask that names directories describes the whole path, not the file name.
        matches = [row["path"] for row in rows
                   if _matches(row["path"] if "/" in mask else Path(row["path"]).name, masks)]
        return {"status": "ok", "project": project, "files": matches[:MAX_RESULTS],
                "match_count": len(matches[:MAX_RESULTS]), "skipped": skipped,
                "truncated": truncated or len(matches) > MAX_RESULTS}

    def _search_paths(self, snapshot, project, relative):
        """Return paths, skipped, truncated and whether relative named one file itself."""
        if relative != ".":
            try:
                target = self._source(snapshot, project, relative, "read")
                read_file(target.parent, target.name, max_bytes=MAX_FILE_BYTES)
                return [relative], Counter(), False, True
            except WorkspaceError as exc:
                # A directory is no regular file, and ignore rules may differ for one.
                if exc.code not in ("UNSAFE_FILE", "WORKSPACE_SOURCE_EXCLUDED"):
                    raise
        rows, skipped, truncated = self._walk(snapshot, project, relative)
        return [row["path"] for row in rows], skipped, truncated, False

    def _search(self, snapshot, project, args):
        pattern = args.get("substring_pattern")
        expression = _compile_regex(pattern)
        include = args.get("paths_include_glob")
        exclude = args.get("paths_exclude_glob")
        before = args.get("context_lines_before", 0)
        after = args.get("context_lines_after", 0)
        code_only = args.get("restrict_search_to_code_files", False)
        if (include is not None and not isinstance(include, str)
                or exclude is not None and not isinstance(exclude, str)
                or type(before) is not int or type(after) is not int
                or not 0 <= before <= 20 or not 0 <= after <= 20
                or type(code_only) is not bool):
            raise WorkspaceError("WORKSPACE_ARGUMENTS_INVALID")
        include = _expand_glob(include) if include else None
        exclude = _expand_glob(exclude) if exclude else None
        results = []
        budget = self._answer_limit(args)
        root = Path(self.tools.projects[project])
        paths, skipped, partial, named = self._search_paths(snapshot, project, self._tree(args))
        truncated = False
        with _RegexSession(expression.pattern) as regex:
            for relative in paths:
                if code_only and Path(relative).suffix.lower() not in _CODE_SUFFIXES:
                    continue
                if include and not _matches(relative, include):
                    continue
                if exclude and _matches(relative, exclude):
                    continue
                try:
                    text = self._text(read_file(root, relative, max_bytes=MAX_FILE_BYTES))
                except WorkspaceError as exc:
                    if named:
                        raise
                    skipped[exc.code] += 1
                    continue
                lines = text.splitlines()
                for index in regex.request("search", text):
                    start, end = max(0, index - before), min(len(lines), index + after + 1)
                    context = "\n".join(lines[start:end])
                    if budget <= 0 or len(results) >= MAX_RESULTS:
                        truncated = True
                        break
                    clipped = context[:budget]
                    truncated = len(clipped) < len(context)
                    results.append({"path": relative, "line": index + 1, "text": clipped})
                    budget -= len(clipped)
                if truncated:
                    break
        return {"status": "ok", "project": project, "matches": results,
                "match_count": len(results), "skipped": skipped,
                "truncated": truncated or partial}

    def _create(self, snapshot, project, args):
        relative = args.get("relative_path")
        target = self._source(snapshot, project, relative, "write")
        content = args.get("content")
        if not isinstance(content, str):
            raise WorkspaceError("WORKSPACE_ARGUMENTS_INVALID")
        data = content.encode()
        try:
            current = read_file(target.parent, target.name, max_bytes=MAX_FILE_BYTES)
        except WorkspaceError as exc:
            if exc.code != "FILE_NOT_FOUND":
                raise
            receipt = write_file(target.parent, target.name, data, create=True)
        else:
            receipt = write_file(target.parent, target.name, data,
                                 expected_sha256=current.sha256)
        return {"status": "ok", "project": project, "path": relative, **receipt}

    def _replace(self, snapshot, project, args):
        relative = args.get("relative_path")
        target = self._source(snapshot, project, relative, "write")
        needle, replacement, mode = args.get("needle"), args.get("repl"), args.get("mode")
        multiple = args.get("allow_multiple_occurrences", False)
        if (not isinstance(needle, str) or not needle or not isinstance(replacement, str)
                or mode not in ("literal", "regex") or type(multiple) is not bool):
            raise WorkspaceError("WORKSPACE_ARGUMENTS_INVALID")
        current = read_file(target.parent, target.name, max_bytes=MAX_FILE_BYTES)
        text = self._text(current)
        try:
            if mode == "literal":
                count = text.count(needle)
                if count == 0 or (count != 1 and not multiple):
                    raise WorkspaceError("WORKSPACE_OCCURRENCE_MISMATCH")
                updated = text.replace(needle, replacement, -1 if multiple else 1)
            else:
                expression = _compile_regex(needle)
                with _RegexSession(expression.pattern) as regex:
                    count, updated = regex.request(
                        "replace", text, replacement, multiple,
                    )
                if count == 0 or (count != 1 and not multiple):
                    raise WorkspaceError("WORKSPACE_OCCURRENCE_MISMATCH")
        except re.error:
            raise WorkspaceError("WORKSPACE_PATTERN_INVALID") from None
        receipt = write_file(target.parent, target.name, updated.encode(),
                             expected_sha256=current.sha256)
        return {"status": "ok", "project": project, "path": relative, **receipt}

    def call(self, name, args):
        try:
            if name not in {"read_file", "list_dir", "find_file", "search_for_pattern",
                            "create_text_file", "replace_content"} or not isinstance(args, dict):
                raise WorkspaceError("WORKSPACE_ARGUMENTS_INVALID")
            project = args.get("project")
            if project not in self.tools.projects:
                raise WorkspaceError("UNKNOWN_PROJECT")
            snapshot, _ = self.tools._context()
            writes = name in {"create_text_file", "replace_content"}
            if writes:
                with self.tools.authority.project_lock(project):
                    with self.tools.authority.admission(snapshot.digest):
                        self.tools._current(snapshot)
                        payload = getattr(self, "_" + ("create" if name == "create_text_file"
                                                       else "replace"))(snapshot, project, args)
                        self.tools._current(snapshot)
            else:
                with self.tools.authority.admission(snapshot.digest):
                    self.tools._current(snapshot)
                    method = {"read_file": self._read, "list_dir": self._list,
                              "find_file": self._find,
                              "search_for_pattern": self._search}[name]
                    payload = method(snapshot, project, args)
                    self.tools._current(snapshot)
            return self._result(payload)
        except WorkspaceError as exc:
            return self._result({"status": "denied", "code": exc.code}, error=True)
        except (OSError, ValueError, TypeError, KeyError, UnicodeError, RecursionError):
            return self._result({"status": "denied", "code": "WORKSPACE_OPERATION_FAILED"},
                                error=True)
