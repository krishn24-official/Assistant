"""
Find files and folders by name, fast, without freezing the assistant.

Found in review (M9): search_files / open_folder used to walk the home folder,
C:\\ and D:\\ (4 levels deep) while the command lock was held. A search for a name
that doesn't exist took 10+ s with a warm disk cache, longer cold, and neither
the hotkey nor "Hey Jarvis" responded meanwhile.

Now:
  1. Ask the Windows Search index (what Explorer's search box uses): ~0.15 s.
  2. Only if the index is unavailable or finds nothing, walk the disk ourselves -
     the user's own folders first, shallow folders before deep ones - and stop
     after a fixed time budget.
Junk locations (node_modules, virtualenvs, AppData, hidden ".something" folders,
Windows itself) are skipped in both.
"""
import os
import re
import time
from collections import deque

INDEX_TIMEOUT_S = 5          # a cold Windows Search service can take ~12 s for its first query
WALK_BUDGET_S = 3.0          # fallback disk walk stops after this long
INDEX_ROWS = 300             # fetch extra rows (same ~0.5 s as 50), then drop junk and rank in Python
USER_DEPTH = 6               # how deep to walk inside the user's own folders
DRIVE_DEPTH = 4              # ... and inside whole drives

_JUNK_DIRS = {
    "node_modules", "site-packages", "__pycache__", "venv", "appdata", "windows", "programdata",
    "$recycle.bin", "system volume information", "$windows.~bt", "$windows.~ws",
}

_CONNECTION ="Provider=Search.CollatorDSO;Extended Properties='Application=Windows';"


def _is_junk_dir(name: str) -> bool:
    n = name.lower()
    return n in _JUNK_DIRS or n.startswith(".") or n.startswith("$")


def is_junk_path(path: str) -> bool:
    """True if any folder on the path is one the user didn't make (or is hidden)."""
    parts = os.path.normpath(path).split(os.sep)
    return any(_is_junk_dir(p) for p in parts[1:-1])      # [0] is the drive, [-1] the item itself


_SEPARATORS = re.compile(r"[\s_\-]+")


def normalise(name: str) -> str:
    """Spoken "voice assistant" must match voice-assistant / voice_assistant / Voice Assistant."""
    return _SEPARATORS.sub(" ", name.lower()).strip()


def _like_pattern(query: str) -> str:
    """The query as a Windows Search LIKE pattern inside '...': wildcards and quotes escaped,
    and each space/dash/underscore turned into '_' (any one character), see normalise()."""
    q = "".join(ch for ch in query if ch >= " ")[:100]
    q = q.replace("[", "[[]").replace("%", "[%]").replace("'", "''")
    q = _SEPARATORS.sub("_", q.strip())
    return f"%{q}%"


def _home() -> str:
    return os.path.expanduser("~")


def _user_folders():
    home = _home()
    names = ["Desktop", "Documents", "Downloads", "Pictures", "Videos", "Music"]
    folders = [os.path.join(home, n) for n in names]
    onedrive = os.environ.get("OneDrive")
    if onedrive:
        folders.append(onedrive)
    return [f for f in folders if os.path.isdir(f)]


def _drives():
    return [f"{d}:\\" for d in "CDEFGH" if os.path.isdir(f"{d}:\\")]


def rank(paths, query: str, max_results: int):
    """Best matches first: exact name, then names starting with the query, then the
    rest; within each, the user's own folders before elsewhere, then shorter paths."""
    q = normalise(query)
    home = os.path.normcase(_home())

    def key(p):
        base = os.path.basename(p)
        name, stem = normalise(base), normalise(os.path.splitext(base)[0])
        match = 0 if q in (name, stem) else 1 if name.startswith(q) else 2
        outside_home = 0 if os.path.normcase(p).startswith(home) else 1
        return match, outside_home, len(p)

    seen, out = set(), []
    for p in sorted(paths, key=key):
        k = os.path.normcase(p)
        if k not in seen:
            seen.add(k)
            out.append(p)
    return out[:max_results]


def _index_search(query: str, only_dirs: bool):
    """Paths from the Windows Search index, or None if the index can't be used."""
    try:
        import pythoncom
        import win32com.client
    except ImportError:
        return None
    try:
        pythoncom.CoInitialize()               # fine if this thread already did it
        initialised = True
    except Exception:
        initialised = False
    try:
        conn = win32com.client.Dispatch("ADODB.Connection")
        conn.Open(_CONNECTION)
        where = f"System.FileName LIKE '{_like_pattern(query)}' AND SCOPE='file:'"
        # (Excluding junk folders in the query made it time out when combined; filtering
        # 300 rows in Python is just as fast and always works.)
        if only_dirs:
            where += " AND System.ItemType = 'Directory'"
        cmd = win32com.client.Dispatch("ADODB.Command")
        cmd.ActiveConnection = conn
        cmd.CommandText = f"SELECT TOP {INDEX_ROWS} System.ItemPathDisplay FROM SystemIndex WHERE {where}"
        cmd.CommandTimeout = INDEX_TIMEOUT_S
        rs = cmd.Execute()[0]
        paths = []
        while not rs.EOF:
            value = rs.Fields.Item(0).Value
            if value:
                paths.append(value)
            rs.MoveNext()
        rs.Close()
        conn.Close()
        return paths
    except Exception as e:                     # service stopped, timed out, not Windows...
        print(f"[file_search] Windows Search index unavailable ({type(e).__name__}), walking the disk instead")
        return None
    finally:
        if initialised:
            pythoncom.CoUninitialize()


def _walk(query: str, only_dirs: bool, max_results: int, budget_s: float, clock=time.monotonic):
    """Breadth-first walk with a time budget. Returns (paths, finished)."""
    q = normalise(query)
    deadline = clock() + budget_s
    results, visited = [], set()
    roots = [(r, USER_DEPTH) for r in _user_folders()] + [(_home(), USER_DEPTH)] + \
            [(d, DRIVE_DEPTH) for d in _drives()]
    for root, max_depth in roots:
        queue = deque([(root, 0)])
        while queue:
            if clock() > deadline:
                return results, False
            path, depth = queue.popleft()
            key = os.path.normcase(os.path.abspath(path))
            if key in visited:
                continue
            visited.add(key)
            try:
                entries = list(os.scandir(path))
            except OSError:
                continue
            for entry in entries:
                try:
                    is_dir = entry.is_dir(follow_symlinks=False)
                except OSError:
                    continue
                if is_dir and _is_junk_dir(entry.name):
                    continue
                if q in normalise(entry.name) and (is_dir or not only_dirs):
                    results.append(entry.path)
                    if len(results) >= max_results:
                        return results, True
                if is_dir and depth + 1 < max_depth:
                    queue.append((entry.path, depth + 1))
    return results, True


def search(query: str, only_dirs: bool = False, max_results: int = 5):
    """Files (and folders) whose name contains `query`, best first.
    Returns (paths, complete): complete is False if the fallback walk ran out of time."""
    query = (query or "").strip()
    if not query:
        return [], True
    found = _index_search(query, only_dirs)
    if found:
        useful = [p for p in found if not is_junk_path(p)]
        if useful:
            return rank(useful, query, max_results), True
    paths, complete = _walk(query, only_dirs, max_results * 4, WALK_BUDGET_S)
    return rank(paths, query, max_results), complete


def warm_up() -> None:
    """Run one tiny query so the first real search doesn't pay the index's cold start (~12 s)."""
    _index_search("warm-up-query", only_dirs=True)
