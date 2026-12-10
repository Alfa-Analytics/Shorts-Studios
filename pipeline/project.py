"""LinkedIn project shorts: the owner's documents about a project (PDF, Word, Markdown, text, links) instead of a podcast.

A project run lives in runs_app/<id> like a video run, with an 11-character id ("pj" + 9 hex) so every app route that
takes a video id works for it. The owner's files are in <run>/sources/, project.json says what the project is called,
who tells it and for whom. Stages 01-05 branch on it:

  01 ingest      read every source -> document.json (paragraphs, each labelled with its file) + meta.json
  02 transcribe  document.json -> transcript.json, engine "document": one segment per paragraph, start = its number,
                 so stage 03's quote check catches anything Claude invents
  03 analyze     prompts/project_brief.md instead of analyze.md (what it is, how it works, how to do it yourself)
  05 script      prompts/project_script.md: hook, what it is, how it works, the 3-5 steps, result, LinkedIn post
06-09 are unchanged; compose also renders a 4:5 copy (house.make aspect "4x5") for the LinkedIn feed.

A LESSON (project.json kind "lesson", OWNER 2026-12-04, the app's "Explain a topic" tab) is an educational short that
explains ONE tech / AI / data topic. It is a project whose documents Claude writes first: stage 01 asks for teaching
notes on the topic (prompts/lesson_notes.md, cached in lesson_notes.json by its inputs) and reads them, plus anything
the owner added, as the documents. 03/05 use lesson_brief.md / lesson_script.md; the design is a doodle lesson
(house.LESSON_NOTE): Qwen-Image draws the big pictures in doodle style, Claude the self-drawing icons/diagrams; 9:16 only.
"""

from __future__ import annotations

import html
import json
import re
import secrets
import time
import zipfile
from html.parser import HTMLParser
from pathlib import Path

from pydantic import BaseModel, Field

from pipeline.errors import ErrorCode, PipelineError
from pipeline.schemas import Meta, ProjectInfo, Segment, SourceInfo, Transcript

PROJECT_FILE = "project.json"
SOURCES = "sources"
DOCUMENT = "document.json"
PASTED = "pasted.txt"  # the text the owner typed or pasted in the app, kept as one more source
PREVIEWS = "pictures/_preview"  # small copies of the owner's uploaded pictures for Claude to look at
PICTURES_PROMPT = "project_pictures.md"
LESSON_NOTES = "lesson_notes.json"  # a lesson's teaching notes: {"key", "title", "notes": [{"heading", "text"}]}
LESSON_NOTES_PROMPT = "lesson_notes.md"
NOTES_LABEL = "Lesson notes"
URL_PREFIX = "project:"
CHANNEL = "Alfa Analytics"
TEXT_EXT = {".md", ".markdown", ".txt", ".rst", ".csv", ".json", ".yaml", ".yml", ".toml", ".py", ".js", ".ts", ".sql", ".ipynb"}
IMAGE_EXT = {".png", ".jpg", ".jpeg", ".webp"}
DOC_EXT = {".pdf", ".docx", ".html", ".htm"} | TEXT_EXT
MAX_PARAGRAPH_WORDS = 120
MAX_WORDS = 40_000  # what one Claude call reads comfortably; the rest of a huge source is cut (and logged)
_ID = re.compile(r"pj[0-9a-f]{9}")


def new_id() -> str:
    return "pj" + secrets.token_hex(5)[:9]


def is_project_url(url: str) -> bool:
    return url.startswith(URL_PREFIX)


def is_project_dir(run_dir: Path) -> bool:
    return (run_dir / PROJECT_FILE).exists()


def load_info(run_dir: Path) -> ProjectInfo:
    return ProjectInfo.model_validate_json((run_dir / PROJECT_FILE).read_text(encoding="utf-8"))


def is_lesson(run_dir: Path) -> bool:
    """An educational short (the "Explain a topic" tab), not a LinkedIn project."""
    try:
        return is_project_dir(run_dir) and load_info(run_dir).kind == "lesson"
    except (OSError, ValueError):
        return False


def is_news(run_dir: Path) -> bool:
    """A news short (OWNER 2026-12-07, Reddit tab > Latest news): a lesson made only from news articles, not doodled."""
    try:
        return is_project_dir(run_dir) and load_info(run_dir).news
    except (OSError, ValueError):
        return False


def create(runs: Path, name: str, *, perspective: str = "we", audience: str = "", links: list[str] | None = None,
           text: str = "", files: list[Path] | None = None, kind: str = "project", level: str = "beginner",
           news: bool = False, art_style: str = "auto") -> str:
    """A new project run: project.json, the sources and request.json (mode project). Returns its id.
    kind "lesson": an educational short about the topic `name` (pictures "mixed": Qwen-Image draws the big pictures in
    doodle style, Claude the self-drawing icons and diagrams)."""
    from pipeline.runner import write_json
    from pipeline.schemas import IngestRequest

    name = re.sub(r"\s+", " ", name or "").strip()[:80]
    if not name:
        raise ValueError("give the topic a name" if kind == "lesson" else "give the project a name")
    pid = new_id()
    d = runs / pid
    (d / SOURCES).mkdir(parents=True)
    links = [u.strip() for u in (links or []) if u.strip().startswith(("http://", "https://"))][:10]
    lesson = kind == "lesson"
    info = ProjectInfo(name=name, perspective="neutral" if perspective == "neutral" or lesson else "we", audience=audience.strip()[:200],
                       links=links, created=time.strftime("%Y-%m-%d %H:%M"), kind="lesson" if lesson else "project",
                       level=level if level in ("beginner", "intermediate", "advanced") else "beginner",
                       # OWNER 2026-12-04: lessons = Qwen big pictures + Claude doodles. A news short: Claude draws everything
                       # (no GPU: GPU 1 is often busy on this shared PC and Qwen-Image needs 20 GB free; clean look either way)
                       pictures=("claude" if news else "mixed") if lesson else None,
                       news=bool(news and lesson), art_style=art_style if news and art_style in ("flat", "line", "blueprint", "cutout") else "auto")  # fmt: skip
    write_json(d / PROJECT_FILE, info)
    if text.strip():
        (d / SOURCES / PASTED).write_text(text.strip(), encoding="utf-8")
    for f in files or []:
        (d / SOURCES / safe_name(f.name)).write_bytes(Path(f).read_bytes())
    write_json(d / "request.json", IngestRequest(url=URL_PREFIX + pid, video_id=pid, mode="project"))
    return pid


def safe_name(name: str) -> str:
    stem, dot, ext = Path(name).name.rpartition(".")
    stem = re.sub(r"[^A-Za-z0-9 ._()-]+", "_", stem if dot else ext).strip(" .")[:80] or "file"
    return f"{stem}.{ext.lower()}" if dot and ext else stem


# ---------------------------------------------------------------- reading the sources


class _Text(HTMLParser):
    """Visible text of an HTML page: no scripts, styles or navigation; block tags become paragraph breaks."""

    SKIP = {"script", "style", "nav", "footer", "header", "noscript", "svg", "form"}
    BLOCK = {"p", "div", "li", "h1", "h2", "h3", "h4", "h5", "h6", "br", "tr", "section", "article", "pre", "blockquote"}

    def __init__(self) -> None:
        super().__init__()
        self.out: list[str] = []
        self.skip = 0

    def handle_starttag(self, tag, attrs):
        if tag in self.SKIP:
            self.skip += 1
        elif tag in self.BLOCK:
            self.out.append("\n\n")

    def handle_endtag(self, tag):
        if tag in self.SKIP and self.skip:
            self.skip -= 1
        elif tag in self.BLOCK:
            self.out.append("\n\n")

    def handle_data(self, data):
        if not self.skip:
            self.out.append(data)


def html_text(raw: str) -> str:
    p = _Text()
    p.feed(raw)
    return html.unescape("".join(p.out))


def docx_text(path: Path) -> str:
    """A Word file is a zip of XML: one paragraph per <w:p>, the text in its <w:t> runs (no python-docx needed)."""
    with zipfile.ZipFile(path) as z:
        xml = z.read("word/document.xml").decode("utf-8", "replace")
    paras = re.findall(r"<w:p[ >].*?</w:p>", xml, re.S)
    return "\n\n".join(html.unescape("".join(re.findall(r"<w:t[^>]*>(.*?)</w:t>", p, re.S))) for p in paras)


_SPACED = re.compile(r"^(?:[A-Z0-9&] ){2,}[A-Z0-9&](?:\s{2,}(?:[A-Z0-9&] )*[A-Z0-9&])*$")  # "A B O U T   T H E   P R O J E C T"
_BULLET = re.compile(r"^\s*(?:[\x7f•●▪◦‣\-–*]|\d{1,2}[.)](?=\s))\s*")  # a bullet or a numbered step ("1. ...")
_CAPS = re.compile(r"^[A-Z0-9][A-Z0-9 &:,/()'.-]{2,70}$")  # a heading set in capitals: "KEY RESULTS", "BUILT WITH: THE TOOLS"
_PAGE = re.compile(r"^(page \d+|\d+ ?/ ?\d+|\d+)$", re.I)


def pdf_blocks(text: str) -> str:
    """One PDF page's text (pypdf gives one line per printed line, no blank lines) -> blank-line separated paragraphs:
    spaced-out headings and short label lines stand alone, every bullet starts its own paragraph, and a line that ends
    a sentence ends its paragraph."""
    out: list[str] = []
    cur: list[str] = []

    def flush() -> None:
        if cur:
            out.append(" ".join(cur))
            cur.clear()

    for raw in text.split("\n"):
        line = raw.strip()
        if not line or _PAGE.match(line):
            flush()
            continue
        if _SPACED.match(line):  # a heading set in spaced capitals
            flush()
            out.append(" ".join(w.replace(" ", "") for w in re.split(r"\s{2,}", line)))
            continue
        if _CAPS.match(line) and re.search(r"[A-Z]{3}", line):  # a heading in plain capitals
            flush()
            out.append(line)
            continue
        if _BULLET.match(raw) and _BULLET.sub("", line):
            flush()
            cur.append(_BULLET.sub("", line))
        elif len(line.split()) <= 6 and not cur and not line.endswith(","):  # a title, a label, a table cell
            out.append(line)
            continue
        else:
            cur.append(line)
        if re.search(r"[.!?:]$", line):
            flush()
    flush()
    return "\n\n".join(out)


def pdf_text(path: Path) -> str:
    from pypdf import PdfReader

    try:
        reader = PdfReader(str(path))
        return "\n\n".join(pdf_blocks(page.extract_text() or "") for page in reader.pages)
    except Exception as e:  # pypdf raises many kinds for broken or encrypted files
        raise ValueError(f"could not read {path.name}: {e}") from e


def notebook_text(raw: str) -> str:
    cells = json.loads(raw).get("cells", [])
    return "\n\n".join("".join(c.get("source", [])) for c in cells if c.get("cell_type") in ("markdown", "code"))


def file_text(path: Path) -> str:
    ext = path.suffix.lower()
    if ext == ".pdf":
        return pdf_text(path)
    if ext == ".docx":
        return docx_text(path)
    raw = path.read_text(encoding="utf-8", errors="replace")
    if ext in (".html", ".htm"):
        return html_text(raw)
    if ext == ".ipynb":
        return notebook_text(raw)
    return raw


def raw_readme_urls(url: str) -> list[str]:
    """A GitHub repo page -> its README as plain Markdown (the page itself is mostly navigation)."""
    m = re.fullmatch(r"https?://github\.com/([^/]+)/([^/#?]+?)(?:\.git)?/?(?:[#?].*)?", url.strip())
    if not m:
        return []
    o, r = m.groups()
    return [f"https://raw.githubusercontent.com/{o}/{r}/HEAD/{n}" for n in ("README.md", "readme.md", "README.rst", "README")]


def link_text(url: str, timeout: float = 20.0) -> str:
    import httpx

    headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) shorts-pipeline project reader"}
    with httpx.Client(follow_redirects=True, timeout=timeout, headers=headers) as c:
        for raw in raw_readme_urls(url):
            r = c.get(raw)
            if r.status_code == 200 and r.text.strip():
                return r.text
        r = c.get(url)
        r.raise_for_status()
        if "html" in r.headers.get("content-type", "html"):
            return html_text(r.text)
        return r.text


def paragraphs(text: str) -> list[str]:
    """Blank-line separated paragraphs, lines inside one joined, Markdown noise removed, long ones split."""
    text = re.sub(r"```.*?```", lambda m: "\n\n" + m.group(0).replace("\n\n", "\n") + "\n\n", text, flags=re.S)
    out: list[str] = []
    for block in re.split(r"\n\s*\n", text.replace("\r\n", "\n")):
        lines = [ln.strip() for ln in block.split("\n") if ln.strip()]
        if not lines:
            continue
        # a list or a table keeps one line per item; prose lines are one sentence broken by the PDF
        listy = sum(bool(re.match(r"([-*+•]|\d+[.)]|\|)\s?", ln)) for ln in lines) >= max(2, len(lines) // 2)
        joined = " ; ".join(lines) if listy else " ".join(lines)
        joined = re.sub(r"!\[[^\]]*\]\([^)]*\)", "", joined)  # images
        joined = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", joined)  # links keep their words
        joined = re.sub(r"<[^>]+>", " ", joined)
        joined = re.sub(r"\s+", " ", joined).strip(" #>")
        if len(re.findall(r"[A-Za-z0-9]", joined)) < 3:
            continue
        words = joined.split()
        for i in range(0, len(words), MAX_PARAGRAPH_WORDS):
            out.append(" ".join(words[i : i + MAX_PARAGRAPH_WORDS]))
    return out


def read_sources(run_dir: Path, info: ProjectInfo, log) -> tuple[list[dict], list[str]]:
    """Every source as {"source": label, "text": paragraph}, in a stable order: pasted text, files (by name), links.
    Also returns the problems (a file that could not be read) so the owner hears about them."""
    items: list[dict] = []
    problems: list[str] = []
    src = run_dir / SOURCES
    files = sorted((f for f in src.iterdir() if f.is_file()), key=lambda f: (f.name != PASTED, f.name.lower())) if src.exists() else []
    for f in files:
        if f.suffix.lower() in IMAGE_EXT:
            continue
        if f.suffix.lower() not in DOC_EXT:
            problems.append(f"{f.name}: this kind of file is not read (use PDF, Word, Markdown, text or HTML)")
            continue
        try:
            label = ("News summary" if info.news else "Notes") if f.name == PASTED else f.name
            items += [{"source": label, "text": p} for p in paragraphs(file_text(f))]
        except (ValueError, OSError, KeyError, zipfile.BadZipFile, json.JSONDecodeError) as e:
            problems.append(f"{f.name}: {e}")
    for url in info.links:
        try:
            items += [{"source": url, "text": p} for p in paragraphs(link_text(url))]
        except Exception as e:  # network errors of every kind: the other sources still count
            problems.append(f"{url}: could not be read ({e.__class__.__name__})")
    for p in problems:
        log.warning("project source problem: %s", p)
    total, kept = 0, []
    for it in items:
        total += len(it["text"].split())
        if total > MAX_WORDS:
            log.warning("project sources are %s+ words: only the first %d words are read", f"{total:,}", MAX_WORDS)
            break
        kept.append(it)
    return kept, problems


def images(run_dir: Path) -> list[Path]:
    """The pictures the owner uploaded on purpose (sources/*.png|jpg|webp), shown in the short as they are. Pictures
    inside PDFs are NOT used (OWNER 2026-11-30): the short illustrates everything itself, simply and clearly."""
    src = run_dir / SOURCES
    return sorted((f for f in src.iterdir() if f.is_file() and f.suffix.lower() in IMAGE_EXT), key=lambda f: f.name.lower()) if src.exists() else []


def picture_notes(run_dir: Path) -> dict[str, str]:
    """file name -> what Claude saw in it (stage 01), so the design shows each picture where the narration is about it."""
    f = run_dir / DOCUMENT
    if not f.exists():
        return {}
    return {p["file"]: p["about"] for p in json.loads(f.read_text(encoding="utf-8")).get("pictures", [])}


class _PictureNote(BaseModel):
    file: str = Field(description="The file name exactly as given")
    about: str = Field(description="8-20 words: what the picture shows, e.g. 'dashboard: review queue table of invoices with status tags'")


class _PictureNotes(BaseModel):
    pictures: list[_PictureNote]


def describe_pictures(ctx, files: list[Path]) -> dict[str, str]:
    """One look by Claude at small previews of the project's pictures. A failure only costs the descriptions."""
    from pipeline import llm
    from pipeline.tools import find_exe

    if not files:
        return {}
    ffmpeg = find_exe("ffmpeg")
    prev_dir = ctx.run_dir / PREVIEWS
    prev_dir.mkdir(parents=True, exist_ok=True)
    previews = []
    for f in files:
        p = prev_dir / (f.stem + ".jpg")
        if ffmpeg:
            import subprocess

            subprocess.run([ffmpeg, "-v", "error", "-y", "-i", str(f), "-vf", "scale='min(1000,iw)':-2", "-q:v", "4", str(p)],
                           capture_output=True, timeout=60)  # fmt: skip
        previews.append(p if p.exists() else f)
    names = "\n".join(f"{i + 1}. {f.name}" for i, f in enumerate(files))
    try:
        rep = llm.complete(PICTURES_PROMPT, f"The pictures, in order:\n{names}\n", _PictureNotes, engine=llm.engine_for(ctx.config, "photo"),
                           config=ctx.config, images=previews)  # fmt: skip
    except Exception as e:  # noqa: BLE001
        ctx.log.warning("project pictures not described (%s): the design sees only their file names", e)
        return {}
    known = {f.name for f in files}
    return {n.file: n.about.strip() for n in rep.pictures if n.file in known}


# ---------------------------------------------------------------- lessons: Claude's teaching notes


class _NotePara(BaseModel):
    heading: str = Field(description="The section this paragraph belongs to, 1-5 words (repeat it for every paragraph of the section)")
    text: str = Field(description="One paragraph, 2-5 plain sentences")


class _LessonNotes(BaseModel):
    title: str = Field(description="The topic as a short title, 2-8 words")
    notes: list[_NotePara] = Field(description="12-30 paragraphs in teaching order")


def lesson_notes(ctx, info: ProjectInfo, owner_items: list[dict]) -> list[dict]:
    """A lesson's teaching notes (one Claude call, cached in lesson_notes.json by its inputs): the paragraphs the rest of
    the pipeline treats as the documents. The owner's own material (pasted text, files, links) goes in too, so the notes
    agree with it."""
    import hashlib

    from pipeline import llm
    from pipeline.stages.analyze import owner_notes

    run_dir = ctx.run_dir
    material = "\n".join(f"[{it['source']}] {it['text']}" for it in owner_items)[:60_000]
    notes_txt = owner_notes(run_dir)
    eng = llm.engine_for(ctx.config, "analyze")
    prompt = (llm.PROMPTS_DIR / LESSON_NOTES_PROMPT).read_text(encoding="utf-8")
    key = hashlib.sha1(json.dumps([info.name, info.level, info.audience, notes_txt, material, prompt, eng]).encode()).hexdigest()[:16]
    f = run_dir / LESSON_NOTES
    if f.exists():
        try:
            old = json.loads(f.read_text(encoding="utf-8"))
            if old.get("key") == key and old.get("notes"):
                ctx.log.info("lesson notes: cached (%d paragraphs)", len(old["notes"]))
                return [{"source": NOTES_LABEL, "text": n["text"]} for n in old["notes"]]
        except (OSError, ValueError):
            pass
    inp = (f"TOPIC: {info.name}\nLEVEL: {info.level}\nAUDIENCE: {info.audience or '(not given)'}\n"
           f"THE OWNER'S INSTRUCTIONS: {notes_txt or '(none)'}\n\n"
           + (f"THE OWNER'S OWN MATERIAL ({len(owner_items)} paragraphs; it wins over your own knowledge):\n{material}\n" if owner_items
              else "THE OWNER'S OWN MATERIAL: (none: write from your own knowledge)\n"))  # fmt: skip
    rep = llm.complete(LESSON_NOTES_PROMPT, inp, _LessonNotes, engine=eng, config=ctx.config)
    notes = [{"heading": n.heading.strip(), "text": re.sub(r"\s+", " ", n.text).strip()} for n in rep.notes if n.text.strip()]
    f.write_text(json.dumps({"key": key, "title": rep.title, "notes": notes}, indent=1, ensure_ascii=False), encoding="utf-8")
    ctx.log.info("lesson notes: %d paragraphs (%s words) on %r", len(notes), f"{sum(len(n['text'].split()) for n in notes):,}", info.name)
    return [{"source": NOTES_LABEL, "text": n["text"]} for n in notes]


# ---------------------------------------------------------------- stages 01 and 02


def ingest(ctx) -> Meta:
    """Stage 01 for a project: read the sources into document.json. No download, no audio."""
    run_dir = ctx.run_dir
    if not is_project_dir(run_dir):
        raise PipelineError(ErrorCode.INVALID_RECORD, f"{PROJECT_FILE} is missing in {run_dir}", stage=ctx.stage.label)
    info = load_info(run_dir)
    items, problems = read_sources(run_dir, info, ctx.log)
    if info.kind == "lesson" and not info.news:  # Claude's teaching notes first, then whatever the owner added (news: the articles only)
        try:
            items = lesson_notes(ctx, info, items) + items
        except PipelineError:
            raise
        except Exception as e:  # noqa: BLE001  (an LLM failure of any kind: say what happened)
            raise PipelineError(ErrorCode.STAGE_FAILED, f"the lesson notes could not be written: {e}", stage=ctx.stage.label) from e
    if len(items) < 3:
        raise PipelineError(ErrorCode.INVALID_RECORD, "the project's sources have almost no readable text: add a PDF, a README, a "
                            "Word file, a link or paste a description" + (f" ({'; '.join(problems)})" if problems else ""),
                            stage=ctx.stage.label)  # fmt: skip
    shots = images(run_dir)
    notes = describe_pictures(ctx, shots[:8])
    pictures = [{"file": f.name, "about": notes.get(f.name, "")} for f in shots]
    (run_dir / DOCUMENT).write_text(json.dumps({"paragraphs": items, "problems": problems, "pictures": pictures}, indent=1, ensure_ascii=False),
                                    encoding="utf-8")  # fmt: skip
    ctx.log.info("project %r: %d paragraphs (%s words) from %d source(s); %d picture(s)", info.name, len(items),
                 f"{sum(len(i['text'].split()) for i in items):,}", len({i['source'] for i in items}), len(shots))  # fmt: skip
    return Meta(video_id=run_dir.name, url=URL_PREFIX + run_dir.name, title=info.name, channel=CHANNEL, duration_s=float(len(items)),
                audio_file="", info_json_file=DOCUMENT)  # fmt: skip


def transcript(ctx, meta: Meta, source: SourceInfo) -> Transcript:
    """Stage 02 for a project: the paragraphs as segments, start = the paragraph's number, speaker = its file."""
    items = json.loads((ctx.run_dir / DOCUMENT).read_text(encoding="utf-8"))["paragraphs"]
    segs = [Segment(start=float(i), end=float(i + 1), speaker=it["source"], text=it["text"]) for i, it in enumerate(items)]
    return Transcript(source=source, engine="document", language="en", segments=segs)


def document_lines(t: Transcript) -> str:
    """The documents as Claude reads them: '[12] README.md: text'."""
    return "\n".join(f"[{int(s.start)}] {s.speaker}: {s.text}" for s in t.segments)
