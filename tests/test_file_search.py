"""Review M9: file search / open folder must not freeze the assistant.
The Windows Search index is used first; the disk walk is only a time-limited fallback."""
import os
from unittest import mock

import pytest

import executor
import file_search


@pytest.fixture()
def tree(tmp_path, monkeypatch):
    """A fake home folder; no real drives, no real index."""
    home = tmp_path / "home"
    for d in ["Desktop/Voice-Assistant-New", "Documents/taxes", "Documents/node_modules/resume",
              "Documents/.cache/resume", "Downloads", "AppData/Local/resume", "deep/a/b/c/d/e/f/g"]:
        (home / d).mkdir(parents=True)
    for f in ["Documents/taxes/Resume_2026.pdf", "Downloads/resume.docx", "deep/a/b/c/d/e/f/g/resume.txt",
              "Documents/node_modules/resume/index.js"]:
        (home / f).write_text("x")
    monkeypatch.setattr(file_search, "_home", lambda: str(home))
    monkeypatch.setattr(file_search, "_user_folders",
                        lambda: [str(home / n) for n in ("Desktop", "Documents", "Downloads")])
    monkeypatch.setattr(file_search, "_drives", lambda: [])
    monkeypatch.setattr(file_search, "_index_search", lambda q, only_dirs: None)    # index "unavailable"
    return home


def test_walk_finds_files_skips_junk_and_ranks_best_first(tree):
    paths, complete = file_search.search("resume")
    names = [os.path.relpath(p, tree) for p in paths]
    assert complete
    assert names[0] == os.path.join("Downloads", "resume.docx")           # exact name first
    assert os.path.join("Documents", "taxes", "Resume_2026.pdf") in names
    assert not any("node_modules" in n or ".cache" in n or "AppData" in n for n in names)
    assert not any(n.endswith("resume.txt") for n in names)               # deeper than USER_DEPTH


def test_spoken_words_match_dashes_and_underscores(tree):
    paths, _ = file_search.search("voice assistant", only_dirs=True)
    assert [os.path.basename(p) for p in paths] == ["Voice-Assistant-New"]


def test_walk_stops_when_out_of_time(tree, monkeypatch):
    ticks = iter(range(0, 1000, 2))                       # every directory "takes" 2 seconds
    paths, complete = file_search._walk("nothing-like-this", False, 5, budget_s=3, clock=lambda: next(ticks))
    assert (paths, complete) == ([], False)


def test_index_results_are_used_without_walking(tree, monkeypatch):
    found = [r"C:\Users\me\AppData\Roaming\x\resume.txt", r"C:\Users\me\Documents\Resume.pdf",
             r"C:\Users\me\proj\node_modules\resume\README.md", r"C:\Users\me\.cursor\resume.md"]
    monkeypatch.setattr(file_search, "_index_search", lambda q, only_dirs: found)
    with mock.patch.object(file_search, "_walk") as walk:
        paths, complete = file_search.search("resume")
    walk.assert_not_called()
    assert (paths, complete) == ([r"C:\Users\me\Documents\Resume.pdf"], True)


def test_index_with_only_junk_falls_back_to_walk(tree, monkeypatch):
    monkeypatch.setattr(file_search, "_index_search",
                        lambda q, only_dirs: [r"C:\x\node_modules\resume\a.js"])
    paths, _ = file_search.search("resume")
    assert any(p.endswith("resume.docx") for p in paths)


@pytest.mark.parametrize("query, pattern", [
    ("resume", "%resume%"),
    ("it's", "%it''s%"),                              # quote can't end the SQL string
    ("100% done", "%100[%]_done%"),                   # % is literal, the space matches any separator
    ("my_file", "%my_file%"),
    ("[draft]", "%[[]draft]%"),
    ("voice assistant", "%voice_assistant%"),
])
def test_like_pattern_escapes_sql(query, pattern):
    assert file_search._like_pattern(query) == pattern


def test_empty_query_finds_nothing():
    assert file_search.search("   ") == ([], True)


def test_search_files_reply_says_when_the_search_was_cut_short():
    with mock.patch.object(file_search, "search", return_value=([], False)):
        out = executor.search_files("tax return")
    assert out.startswith("Couldn't find anything matching 'tax return'.")
    assert "stopped looking" in out
    with mock.patch.object(file_search, "search", return_value=([], True)):
        assert executor.search_files("tax return") == "Couldn't find anything matching 'tax return'."


def test_search_files_lists_names(tmp_path):
    hits = [str(tmp_path / n) for n in ("a.pdf", "b.pdf", "c.pdf", "d.pdf")]
    with mock.patch.object(file_search, "search", return_value=(hits, True)):
        out = executor.search_files("pdf")
    assert out == "Found 4 matches, including a.pdf, b.pdf, c.pdf and 1 more. Full paths printed in the console."


def test_open_folder_opens_the_found_folder(tmp_path):
    with mock.patch.object(file_search, "search", return_value=([str(tmp_path)], True)) as search, \
         mock.patch.object(executor.os, "startfile", create=True) as start:
        out = executor.open_folder("projects")
    search.assert_called_once_with("projects", only_dirs=True, max_results=1)
    start.assert_called_once_with(str(tmp_path))
    assert out == "Opening projects folder."


def test_open_folder_not_found():
    with mock.patch.object(file_search, "search", return_value=([], False)):
        out = executor.open_folder("projects")
    assert out.startswith("Couldn't find a folder named 'projects'.") and "stopped looking" in out
