import json
import sys
from pathlib import Path
from unittest.mock import Mock

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src/subs'))
from tiro_subs import gui, webui


@pytest.fixture
def app(tmp_path, monkeypatch):
    a = webui.WebApp.__new__(webui.WebApp)
    a.videos = [gui.Video(x) for x in 'abcd']
    for v in a.videos:
        v.state = 'failed'
    a.worker = a.preview = a.stop_video = None
    a.cancelling = a.pending_start = False
    a.settings, a.events, a.retries = {}, [], []
    a.invoke = lambda fn: fn()
    a.start_btn = {'state': 'normal'}
    var = webui.Var
    a.do_subs, a.do_wm, a.subs_fresh = var(True), var(False), var(False)
    a.rows = [dict(var=var(True), code='original', font=var('Arial'))]
    a.default_lang, a.out_mode = 'original', var('beside')
    a.size_value = lambda row: 'auto'
    a.output_for = lambda v: v.source + '.mkv'
    a.save = a.stop_compare = a.refresh_wm = a.refresh_lines = Mock()
    a.show_message = a.remove_partials = Mock()
    monkeypatch.setattr(gui.paths, 'cache_dir', lambda: str(tmp_path))
    monkeypatch.setattr(gui, 'worker_cmd', Mock())
    monkeypatch.setattr(gui, 'worker_env', Mock())
    monkeypatch.setattr(gui, 'JobObject', Mock())
    monkeypatch.setattr(gui.subprocess, 'Popen', lambda *args, **kw: Mock(returncode=0))
    monkeypatch.setattr(gui.threading, 'Thread', Mock())
    return a


def job(a):
    return json.loads(Path(a.job_file).read_text('utf8'))


def finish(a):
    a.job_finished = True
    a.finish_job(a.worker)


def test_queue_chain(app):
    retry = webui.Api(app).retry
    app.start()
    original = app.worker
    for i in [2, 0, 1]:
        app.videos[i].state = 'failed'
    app.videos[3].state = 'running'
    for i in [2, 2, 0]:
        retry(i)
        assert app.videos[i].state == 'waiting'
    assert app.worker is original and job(app)['videos'] == list('abcd')
    app.videos[3].state = 'done'
    finish(app)
    assert app.worker is not original and job(app)['videos'] == ['c', 'a']
    assert not job(app)['fresh']
    app.running[0].state = 'failed'
    retry(2)
    retry(1)
    app.running[1].state = 'done'
    finish(app)
    assert job(app)['videos'] == ['c', 'b']
    finish(app)
    assert app.worker is None


@pytest.mark.parametrize('fresh', [False, True])
def test_queue_idle_cancel(app, fresh):
    app.subs_fresh.set(fresh)
    api = webui.Api(app)
    api.retry(1)
    api.retry(1)
    assert app.videos[1].state == 'waiting' and not app.retries
    assert job(app)['videos'] == ['b'] and job(app)['fresh'] is fresh
    api.retry(0)
    api.cancel()
    api.retry(2)
    assert not app.retries and app.videos[0].state == 'failed'
    finish(app)
    assert app.worker is None


def test_queue_dom():
    pw = pytest.importorskip('playwright.sync_api')
    with pw.sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        page = browser.new_page()
        page.goto((ROOT / 'src/subs/tiro_subs/web/index.html').as_uri(), wait_until='networkidle')
        page.evaluate('''() => {window.calls = []; api = {retry:i=>calls.push(i)};
            wire(); show('main'); document.body.classList.remove('booting'); }''')
        for code, label, idle in [('en', 'Retry', False), ('zh-Hans', '\u91cd\u8bd5', True)]:
            lines = (ROOT / f'share/lang/{code}.txt').read_text('utf8').splitlines()
            text = next(s.split('=', 1)[1].strip() for s in lines if s.startswith('videos.retry ='))
            page.evaluate('''([text,idle])=>{STR.table['videos.retry']=text;
                renderQueue({videos:[{i:3,state:'failed',name:'test',error:'network'}],
                    idle,can:{pause:true},output:{},tasks:{}})}''', [text, idle])
            button = page.locator('[data-act=retry]')
            assert button.inner_text() == label
            button.click(timeout=2500)
        assert page.evaluate('calls') == [3, 3]
        browser.close()


@pytest.mark.parametrize('code, expected', list(enumerate([
    'not_a_file', 'no_key', 'translation_failed', 'no_gpu', 'bad_key',
    'quota', 'network', 'model_not_found', 'unexpected'], 2)))
def test_child_exit(code, expected, tmp_path):
    from tiro_subs import worker, supervision
    error = supervision.ChildError('child_exit', f'Child exited {code}: detail')
    assert worker.classify(error, str(tmp_path / 'missing')) == expected


@pytest.mark.parametrize('latency', [0, 95])
def test_network_budget(monkeypatch, latency, capsys):
    from tiro_subs import providers, pipeline, supervision
    sleeps = []
    now = 0

    def offline(req, timeout):
        nonlocal now
        now += min(timeout, latency)
        raise providers.urllib.error.URLError('offline')

    def sleep(seconds):
        nonlocal now
        sleeps.append(seconds)
        now += seconds

    monkeypatch.setattr(providers.urllib.request, 'urlopen', offline)
    monkeypatch.setattr(providers, 'time', Mock(monotonic=lambda: now, sleep=sleep,
                                               monotonic_ns=lambda: int(now * 1e9)))
    client = providers.Anthropic('', 'test', None, 'https://example.invalid', pipeline.Log(None))
    for _ in range(2):  # a queued chunk cannot get another 30 minutes
        with pytest.raises(providers.ApiError) as exc:
            client.message('system', 'text')
        assert exc.value.kind == 'network' and pipeline.EXIT_FOR_ERROR[exc.value.kind] == 8
        assert now == providers.NETWORK_WAIT_SECONDS == 1800
    assert sleeps[:6] == [4, 8, 16, 32, 60, 60] and max(sleeps) == 60
    lines = capsys.readouterr().err.splitlines()
    signals = [supervision.json_progress(line) for line in lines]
    assert None not in signals and len(set(signals)) == len(sleeps)
    assert all(supervision.network_progress(line) == sig for line, sig in zip(lines, signals))
    assert supervision.network_progress('still waiting') is None
