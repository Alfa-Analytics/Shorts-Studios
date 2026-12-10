"""LinkedIn project shorts (pipeline/project.py): the owner's files instead of a podcast, stages 01-05 branch on it."""

from __future__ import annotations

import json
import zipfile

import pytest

from pipeline import llm, project
from pipeline.config import Config
from pipeline.runner import run_stages
from pipeline.schemas import Analysis, Script, Transcript
from pipeline.scriptlint import lint_script
from pipeline.stages import BY_ID
from pipeline.stages.publish import linkedin_post

README = """# Lead Scorer

We built an n8n workflow that scores every inbound lead with Claude in under 30 seconds.

## How it works

- A Typeform webhook sends the lead to n8n
- A Claude node scores it from 1 to 10
- Leads above 7 go to the sales channel in Slack

## Results

The sales team stopped copying leads by hand and saved 12 hours a week.
"""


def _pdf(text: str) -> bytes:
    """A minimal one-page PDF with one line of text (Helvetica), xref offsets computed."""
    stream = f"BT /F1 12 Tf 72 720 Td ({text}) Tj ET".encode()
    objs = [b"<< /Type /Catalog /Pages 2 0 R >>", b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>",
            b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream",
            b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]  # fmt: skip
    out, offs = bytearray(b"%PDF-1.4\n"), []
    for i, o in enumerate(objs, start=1):
        offs.append(len(out))
        out += b"%d 0 obj\n" % i + o + b"\nendobj\n"
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objs) + 1) + b"".join(b"%010d 00000 n \n" % o for o in offs)
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objs) + 1, xref)
    return bytes(out)


def _docx(paras: list[str]) -> bytes:
    import io

    body = "".join(f"<w:p><w:r><w:t>{p}</w:t></w:r></w:p>" for p in paras)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("word/document.xml", f'<w:document xmlns:w="x"><w:body>{body}</w:body></w:document>')
    return buf.getvalue()


def test_every_kind_of_source_becomes_paragraphs(tmp_path):
    paras = project.paragraphs(README)
    assert paras[0] == "Lead Scorer"
    assert any(p.startswith("- A Typeform webhook") and " ; - A Claude node" in p for p in paras)  # a list stays one item per line
    assert project.paragraphs("x " * 300)[0].count("x") == project.MAX_PARAGRAPH_WORDS  # long blocks are split
    assert project.paragraphs("see [the docs](https://a.b) ![img](i.png)") == ["see the docs"]
    (tmp_path / "a.pdf").write_bytes(_pdf("Leads are scored in 30 seconds"))
    assert "scored in 30 seconds" in project.file_text(tmp_path / "a.pdf")
    (tmp_path / "b.docx").write_bytes(_docx(["First part", "Second &amp; last"]))
    assert project.file_text(tmp_path / "b.docx") == "First part\n\nSecond & last"
    html = "<html><nav>Menu</nav><script>x=1</script><h1>Title</h1><p>Body text here</p></html>"
    assert project.html_text(html).split() == ["Title", "Body", "text", "here"]
    assert project.raw_readme_urls("https://github.com/acme/scorer")[0] == "https://raw.githubusercontent.com/acme/scorer/HEAD/README.md"
    assert project.raw_readme_urls("https://example.com/post") == []
    assert project.safe_name("../../evil name?.PDF") == "evil name_.pdf"


def test_pdf_lines_become_real_paragraphs():
    page = ("AI Invoice Extractor\nPage 1\nA B O U T   T H E   P R O J E C T\nMany small businesses still type their invoices by\n"
            "hand. It takes hours every\nweek.\nW H A T   I T   D O E S\n \x7f Picks up invoices from an email inbox, an upload page,\n"
            "or a photo.\n\x7f Pulls out 14 details from each one.\n")  # fmt: skip
    assert project.paragraphs(project.pdf_blocks(page)) == [
        "AI Invoice Extractor", "ABOUT THE PROJECT", "Many small businesses still type their invoices by hand. It takes hours every week.",
        "WHAT IT DOES", "Picks up invoices from an email inbox, an upload page, or a photo.", "Pulls out 14 details from each one."]  # fmt: skip
    assert not hasattr(project, "pdf_images")  # OWNER 2026-11-30: pictures inside PDFs are never used; the short illustrates itself


@pytest.fixture
def fake(monkeypatch):
    holder = {}

    class Fake:
        def __init__(self, replies):
            self.replies, self.calls = list(replies), []

        def raw(self, system_prompt, user_input):
            self.calls.append((system_prompt, user_input))
            return llm.RawReply(text=self.replies.pop(0), cost_usd=0.1, usage={})

    def install(*replies):
        holder["be"] = Fake([json.dumps(r) for r in replies])
        monkeypatch.setitem(llm.BACKENDS, "claude", lambda cfg: holder["be"])
        return holder["be"]

    return install


def brief_reply(quote: str) -> dict:
    summary = {"about": "An n8n lead scorer.", "people": [], "main_points": ["It scores leads."], "tone": "case study", "caution": None,
               "topics": [{"name": "How it works", "about": "The flow.", "start": 0, "end": 4}]}  # fmt: skip
    m = {"id": "m01", "start": 0, "end": 6, "speaker": "README.md", "topic": "Lead scoring", "claim": "How we score leads.", "why_it_matters": "x",
         "quote_verbatim": quote, "hook_potential": 8, "emotional_intensity": 5, "standalone": True, "angle": "how-to"}  # fmt: skip
    bad = {**m, "id": "m02", "quote_verbatim": "We doubled revenue for forty clients across three continents in a year"}
    return {"summary": summary, "moments": [m, bad], "selection": [{"moment_id": "m01", "angle": "how-to", "reason": "the recap"}]}


def test_a_project_runs_stages_01_to_04_from_its_files(tmp_path, fake, monkeypatch):
    cfg = Config(runs_dir=str(tmp_path / "runs"))
    seen = []
    monkeypatch.setattr(project, "describe_pictures", lambda ctx, files: seen.extend(files) or {f.name: "dashboard of scored leads" for f in files})
    readme = tmp_path / "README.md"
    readme.write_text(README, encoding="utf-8")
    shot = tmp_path / "crm-dashboard.png"
    shot.write_bytes(b"\x89PNG fake")
    pid = project.create(cfg.runs_path, "Lead Scorer", perspective="neutral", audience="sales ops", text="Built in one afternoon.",
                         files=[readme, shot])  # fmt: skip
    assert project._ID.fullmatch(pid) and len(pid) == 11  # fits every app route that takes a video id
    be = fake(brief_reply("We built an n8n workflow that scores every inbound lead with Claude in under 30 seconds."))
    res = run_stages(pid, cfg, [BY_ID[i] for i in ("01", "02", "03", "04")])
    assert res.status == "done", res.error_message
    d = cfg.runs_path / pid
    meta = json.loads((d / "meta.json").read_text(encoding="utf-8"))
    assert meta["url"] == f"project:{pid}" and meta["title"] == "Lead Scorer" and meta["channel"] == "Alfa Analytics"
    t = Transcript.model_validate_json((d / "transcript.json").read_text(encoding="utf-8"))
    assert t.engine == "document" and t.segments[0].speaker == "Notes" and t.segments[1].speaker == "README.md"
    assert [s.start for s in t.segments[:3]] == [0.0, 1.0, 2.0]
    a = Analysis.model_validate_json((d / "analysis.json").read_text(encoding="utf-8"))
    assert [m.id for m in a.moments] == ["m01"] and "not found" in a.dropped[0].reason  # the invented line is caught
    assert "[2] README.md: We built an n8n workflow" in a.contexts["m01"] and "Results" in a.contexts["m01"]  # every paragraph
    system, user = be.calls[0]
    assert "LinkedIn content producer" in system and "neutral explainer" in system and "sales ops" in system
    assert "{{" not in system and user.startswith("PROJECT: Lead Scorer") and "[0] Notes: Built in one afternoon." in user
    assert project.images(d) == [d / "sources" / "crm-dashboard.png"] and seen == project.images(d)
    assert project.picture_notes(d) == {"crm-dashboard.png": "dashboard of scored leads"}  # the design places it by this


def test_project_scripts_may_reuse_the_documents_words_but_not_invent_numbers():
    cfg = Config()
    base = {"short_id": "s01", "title": "Scoring leads in 30 seconds", "hook": "Our sales team lost hours copying leads.",
            "body": ["We built an n8n workflow that scores every inbound lead with Claude.", "A webhook sends the lead in.",
                     "Claude scores it from 1 to 10.", "Start with a webhook. Then add a Claude node."],
            "payoff": "It saved 12 hours a week.", "caption": "Post", "hashtags": ["#n8n"]}  # fmt: skip
    doc = README
    ok = lint_script(Script(**base), cfg, doc, project=True)
    assert not [e for e in ok.errors if "copied" in e or "number" in e]
    bad = lint_script(Script(**{**base, "payoff": "It saved 40 hours a week."}), cfg, doc, project=True)
    assert any("not in the project's documents: 40" in e for e in bad.errors)
    podcast = lint_script(Script(**base), cfg, doc)  # the podcast rules still forbid copying
    assert any("copied" in e for e in podcast.errors)


def test_the_linkedin_post_keeps_line_breaks_and_ends_with_hashtags():
    sc = Script(short_id="s01", title="t", hook="h", body=["a", "b", "c"], payoff="p", caption="We built it.\\nHere's how.", hashtags=["#n8n", "#ai"])
    assert linkedin_post(sc) == "We built it.\nHere's how.\n\n#n8n #ai\n"


def test_the_app_creates_uploads_and_lists_projects(tmp_path, monkeypatch):
    from pipeline import app

    monkeypatch.setattr(app, "ROOT", tmp_path)
    pid = app.create_project({"name": "  Lead   Scorer ", "perspective": "we", "links": "https://github.com/a/b, nonsense", "notes": "focus on n8n"})["project"]
    d = tmp_path / app.APP_RUNS / pid
    info = project.load_info(d)
    assert info.name == "Lead Scorer" and info.links == ["https://github.com/a/b"] and (d / "owner_notes.txt").read_text() == "focus on n8n"
    assert json.loads((d / "request.json").read_text())["mode"] == "project"
    assert app.save_project_upload(pid, "my notes.md", b"# hi") == {"file": "my notes.md"}
    with pytest.raises(ValueError):
        app.save_project_upload(pid, "virus.exe", b"MZ")
    with pytest.raises(ValueError):
        app.save_project_upload("pj000000000", "a.md", b"x")
    listed = app.projects_list()
    assert listed[0]["project"] == pid and listed[0]["state"] == "new" and listed[0]["sources"] == 1
    (d / "analysis.json").write_text("{}")
    assert app.analysed_videos() == []  # projects have their own tab, not the video list
    assert app.step_names(pid)["01"] == "Read your files" and app.step_names("abcdefghijk") == {}
    # finished project videos go to their own Desktop folder, every other short to Finalized Shorts
    assert app.final_dir(app.APP_RUNS, pid) == app.PROJECTS_DIR and app.final_dir(app.APP_RUNS, "abcdefghijk") == app.APPROVED_DIR
    mp4 = tmp_path / "s01.mp4"
    mp4.write_bytes(b"v")
    monkeypatch.setattr(app, "SHORTS_DIR", tmp_path / "Shorts")
    app.deliver(mp4, "x (4x5).mp4", app.final_dir(app.APP_RUNS, pid))
    assert (app.PROJECTS_DIR / "x (4x5).mp4").exists() and not (app.APPROVED_DIR / "x (4x5).mp4").exists()
