"""Shorts Studio app: URL check, ETA, video byte ranges, log parsing, the generated config."""

from pipeline import app


def test_only_youtube_links_are_accepted():
    assert app.youtube_url("https://www.youtube.com/watch?v=a1mI-ozLyYM") == "a1mI-ozLyYM"
    assert app.youtube_url("https://youtu.be/a1mI-ozLyYM?t=30") == "a1mI-ozLyYM"
    assert app.youtube_url("a1mI-ozLyYM") is None  # a bare id is not a link
    assert app.youtube_url("https://example.com/watch?v=a1mI-ozLyYM") is None
    assert app.youtube_url("file:///c:/x.mp4") is None


def test_eta_counts_later_stages_and_pictures():
    exp = app.expected()  # follows video.template (house: a shorter design + render)
    total = sum(exp.values())
    assert app.eta_seconds({}, None, 0) == total
    stages = {s: {"state": "done"} for s in ("01", "02", "03", "04", "05", "06")}
    left = app.eta_seconds(stages, "07", 100, pictures=(15, 5))
    assert left == 10 * app.PICTURE_S + app.BUILD_S + exp["08"] + exp["09"]
    # a long podcast takes longer to transcribe
    assert app.eta_seconds({}, None, 0, duration_s=3 * 3600) > app.eta_seconds({}, None, 0, duration_s=600)
    # an over-running stage never shows as finished
    assert app.eta_seconds({"01": {"state": "done"}}, "02", 10_000) > 0


def test_byte_ranges_for_the_player():
    assert app.parse_range("bytes=0-99", 1000) == (0, 99)
    assert app.parse_range("bytes=500-", 1000) == (500, 999)
    assert app.parse_range("bytes=-100", 1000) == (900, 999)
    assert app.parse_range("bytes=0-5000", 1000) == (0, 999)
    assert app.parse_range("bytes=2000-", 1000) is None
    assert app.parse_range(None, 1000) is None


def test_job_follows_the_pipeline_log():
    j = app.Job(url="u", video_id="a1mI-ozLyYM")
    j.feed("2026-11-16 22:01:11,000 INFO    stage 05 script: running (input selection.json, hash x)")
    assert j.current == "05" and j.stages["05"]["state"] == "running"
    j.feed("2026-11-16 22:01:55,000 INFO    stage 05 script: done in 44.5s -> scripts.json")
    assert j.stages["05"] == {"state": "done", "seconds": 44.5}
    j.feed("2026-11-16 22:02:00,000 INFO    stage 07 compose: running (input assets.json, hash y)")
    j.feed("2026-11-16 22:07:42,000 INFO    images: 18 picture(s) on GPU 1 (18)")
    j.feed('2026-11-16 22:08:50,000 INFO    qwen: {"id": "k/v", "ok": true, "seconds": 27.3}')
    assert j.pictures == [18, 1] and j.detail == "Picture 1 of 18"
    j.feed("2026-11-16 22:09:00,000 ERROR   stage 07 compose FAILED: [stage 07 compose] boom")
    assert j.stages["07"]["state"] == "failed" and "boom" in j.error
    v = j.view()
    assert [s["id"] for s in v["steps"]][:3] == ["01", "02", "03"] and v["steps"][4]["state"] == "done"


def test_app_config_lets_claude_pick_up_to_three_shorts_in_its_own_folder():
    from pipeline.config import load_config

    c = load_config(app.app_config())
    assert c.select.shorts_per_video == app.APP_MAX_SHORTS and c.select.auto_count
    assert c.select.extra_moments == [] and c.runs_dir == app.APP_RUNS


def test_output_names_are_safe():
    assert app.safe_name('Iran War Expert: "The 8 Weeks"! | Prof', "a1mI-ozLyYM") == "Iran War Expert The 8 Weeks Prof (a1mI-ozLyYM).mp4"
    assert app.safe_name("", "a1mI-ozLyYM") == "a1mI-ozLyYM.mp4"
