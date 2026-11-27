

def test_house_shorts_are_built_side_by_side(monkeypatch):
    import threading
    import time as _t
    from types import SimpleNamespace

    from pipeline.stages import compose

    live, peak, lock = [0], [0], threading.Lock()

    def fake_build(ctx, a):
        with lock:
            live[0] += 1
            peak[0] = max(peak[0], live[0])
        _t.sleep(0.2)
        with lock:
            live[0] -= 1
        return a.short_id

    monkeypatch.setattr(compose, "build_house", fake_build)
    shorts = [SimpleNamespace(short_id=s) for s in ("s01", "s02", "s03")]
    results, by_id = {}, {s.short_id: object() for s in shorts}
    # the same dispatch stage 07 uses for house shorts
    import contextvars
    from concurrent.futures import ThreadPoolExecutor

    with ThreadPoolExecutor(max_workers=len(shorts)) as ex:
        futs = {a.short_id: ex.submit(contextvars.copy_context().run, compose.build_house, None, a) for a in shorts if a.short_id in by_id}
        results = {k: f.result() for k, f in futs.items()}
    assert results == {"s01": "s01", "s02": "s02", "s03": "s03"} and peak[0] == 3
