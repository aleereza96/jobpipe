#!/usr/bin/env python3
"""Local Jobpipe dashboard. Standard library HTTP server; never submits applications."""
import argparse
from collections import deque
from contextlib import contextmanager
import csv
import io
import traceback
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import mimetypes
import os
from pathlib import Path
import re
import signal
import sqlite3
import subprocess
import sys
from socketserver import TCPServer
import threading
import time
import secrets

import websites
import gmail_alerts
import dedup
import search_rank
import runtime_support
import codex_login
from ai_provider import validate_agents
import cv_source
import sources
from urllib.parse import parse_qs, urlsplit
import uuid
import hashlib

APP = Path(__file__).resolve().parent
DATA = Path(os.environ.get('JOBPIPE_DATA_DIR', APP)).resolve()
WEB = APP / 'web'
LOCK = threading.RLock()
RUN = {'state': 'idle', 'started': None, 'finished': None, 'exit_code': None}
LOGS = deque(maxlen=500)
PROCESS = None
GMAIL_PENDING = {}
SOURCE_PREVIEWS = {}
RESCORE_PLANS = {}
GMAIL_SYNC = threading.Lock()
JOB_CV_BUSY = set()


def init_data():
    DATA.mkdir(parents=True, exist_ok=True)
    legacy = os.environ.get('JOBPIPE_LEGACY_DATA_DIR')
    if runtime_support.migrate_legacy(DATA, Path(legacy).resolve() if legacy else None):
        print('Imported existing project-folder data into the Docker data volume. Original files were preserved.', flush=True)
    for name in ('config.json', 'cv.md'):
        dest = DATA / name
        if not dest.exists():
            dest.write_bytes((APP / 'defaults' / name).read_bytes())
    with connect() as con:
        con.execute("CREATE TABLE IF NOT EXISTS feedback(job_id TEXT PRIMARY KEY, decision TEXT NOT NULL, reason TEXT NOT NULL, updated_at TEXT NOT NULL)")
    (DATA / 'inbox').mkdir(exist_ok=True)
    (DATA / 'output').mkdir(exist_ok=True)
    with connect() as con:
        con.execute('''CREATE TABLE IF NOT EXISTS jobs(
            id TEXT PRIMARY KEY, title TEXT, company TEXT, location TEXT, url TEXT,
            score INTEGER, status TEXT, analysis TEXT, found_at TEXT,
            applied_at TEXT, follow_up_at TEXT)''')
        dedup.init(con)
        con.execute('CREATE TABLE IF NOT EXISTS job_cvs(job_id TEXT PRIMARY KEY, cv TEXT NOT NULL, revision INTEGER NOT NULL, base_fingerprint TEXT NOT NULL, updated_at TEXT NOT NULL)')


@contextmanager
def connect():
    con = sqlite3.connect(DATA / 'jobs.db', timeout=15)
    con.row_factory = sqlite3.Row
    try:
        with con:
            yield con
    finally:
        con.close()


def atomic_write(path, text):
    tmp = path.with_name(path.name + '.tmp')
    tmp.write_text(text, encoding='utf-8')
    tmp.replace(path)


def validate_config(changes):
    cfg = json.loads((DATA / 'config.json').read_text(encoding='utf-8'))
    numeric = {'min_score': (0, 100), 'min_salary_eur': (0, 1000000),
               'review_limit': (1, 100), 'min_relevance': (0, 23), 'max_llm_jobs_per_run': (1, 200), 'workers': (1, 8),
               'ai_timeout_seconds': (10, 1800), 'arbeitnow_pages': (1, 30)}
    arrays = {'required_keywords', 'include_keywords', 'exclude_keywords', 'location_keywords', 'visa_keywords', 'role_keywords', 'authorized_countries'}
    strings = {'candidate_note', 'anthropic_model', 'current_country'}
    allowed = set(numeric) | arrays | strings | {'agents', 'agent_assignments', 'sponsorship_required', 'unknown_policy', 'ai_provider', 'codex_model', 'use_arbeitnow', 'boards', 'target_countries', 'english_only', 'exclude_dutch_required', 'relocation_required', 'language_unknown_policy', 'include_unknown_location', 'include_relocation_outside_locations', 'exclude_german_required'}
    if not isinstance(changes, dict) or set(changes) - allowed:
        raise ValueError('Unrecognized settings')
    for key, value in changes.items():
        if key in numeric:
            low, high = numeric[key]
            if type(value) is not int or not low <= value <= high:
                raise ValueError(f'{key} must be a whole number between {low} and {high}')
        elif key in arrays:
            if not isinstance(value, list) or len(value) > 100 or any(not isinstance(x, str) or not x.strip() or len(x) > 200 for x in value):
                raise ValueError(f'{key} must contain nonempty keywords')
        elif key == 'current_country' and (not isinstance(value, str) or len(value) > 80):
            raise ValueError('Enter your current country using at most 80 characters.')
        elif key in strings:
            if not isinstance(value, str) or len(value) > 6000:
                raise ValueError(f'Invalid {key}')
        elif key == 'target_countries':
            if not isinstance(value, list) or any(not isinstance(code, str) or code not in search_rank.COUNTRIES for code in value) or len(value) != len(set(value)):
                raise ValueError('Choose supported countries without duplicates.')
        elif key in ('english_only', 'exclude_dutch_required', 'relocation_required') and type(value) is not bool:
            raise ValueError('Invalid language preference.')
        elif key == 'language_unknown_policy' and value not in ('review', 'exclude'):
            raise ValueError('Choose how to handle unconfirmed English.')
        elif key == 'unknown_policy' and value not in ('review', 'exclude'):
            raise ValueError('Invalid unknown policy')
        elif key == 'sponsorship_required' and type(value) is not bool:
            raise ValueError('Invalid sponsorship setting')
        elif key == 'ai_provider' and value not in ('codex', 'anthropic'):
            raise ValueError('Choose Codex or Anthropic')
        elif key == 'codex_model' and value is not None and (not isinstance(value, str) or len(value) > 100):
            raise ValueError('Invalid Codex model')
        elif key in ('use_arbeitnow', 'include_unknown_location', 'include_relocation_outside_locations', 'exclude_german_required') and type(value) is not bool:
            raise ValueError('Invalid source setting')
        elif key == 'boards':
            if not isinstance(value, dict) or set(value) != {'greenhouse', 'lever'}:
                raise ValueError('Both Greenhouse and Lever boards are required')
            if any(not isinstance(items, list) or len(items) > 100 or any(not isinstance(x, str) or not re.fullmatch(r'[a-zA-Z0-9_-]{1,100}', x) for x in items) for items in value.values()):
                raise ValueError('Board names may contain letters, numbers, underscores and hyphens')
    cfg.update(changes)
    validate_agents(cfg.get('agents', []), cfg.get('agent_assignments', {}))
    old_agents = {a['id']: a for a in json.loads((DATA / 'config.json').read_text()).get('agents', [])}
    for agent in cfg.get('agents', []):
        old = old_agents.get(agent['id'])
        agent['version'] = (old['version'] + int(any(agent[k] != old[k] for k in ('name', 'instructions', 'provider', 'model')))) if old else 1
    return cfg


PROGRESS_KEYS = {
    'DEDUP_COUNTS': ('duplicates', 'reused'),
    'SEARCH_COUNTS': ('found', 'passed', 'sent', 'shortlisted'),
    'SEARCH_FUNNEL': ('collected', 'unique_candidates', 'passed', 'selected_for_ai', 'scored', 'failed', 'needs_review'),
    'RECHECK_COUNTS': ('checked', 'requeued'),
}


def progress_records(line):
    """Decode concatenated records too; one bad update must never kill the monitor."""
    remaining = line.rstrip('\r\n')
    decoder = json.JSONDecoder()
    records = []
    while remaining.strip():
        remaining = remaining.lstrip()
        kind = next((name for name in PROGRESS_KEYS if remaining.startswith(name + ' ')), None)
        if not kind:
            records.append(('log', remaining[:2000])); break
        try:
            payload, used = decoder.raw_decode(remaining[len(kind)+1:].lstrip())
            if not isinstance(payload, dict) or any(type(payload.get(key)) is not int or payload[key] < 0 for key in PROGRESS_KEYS[kind]):
                raise ValueError('Invalid progress counters')
            records.append((kind, payload))
            remaining = remaining[len(kind)+1:].lstrip()[used:]
        except (ValueError, TypeError):
            records.append(('log', 'A progress update could not be read; the search is still monitored.')); break
    return records


def watch(process):
    try:
        for line in process.stdout:
            for kind, payload in progress_records(line):
                with LOCK:
                    if kind == 'DEDUP_COUNTS':
                        RUN['dedup'] = payload
                    elif kind == 'SEARCH_FUNNEL':
                        RUN['funnel'] = payload
                        try:
                            atomic_write(DATA / 'last-search.json', json.dumps(payload))
                        except OSError:
                            LOGS.append('Could not save the search breakdown; current progress is still shown.')
                    elif kind == 'SEARCH_COUNTS':
                        RUN['counts'] = payload
                    elif kind == 'RECHECK_COUNTS':
                        LOGS.append(f"Rechecked {payload['checked']} local rejections; {payload['requeued']} recovered for scoring.")
                    else:
                        LOGS.append(payload)
        code = process.wait()
        with LOCK:
            RUN.update(state=('stopped' if RUN['state'] == 'stopping' else 'completed' if code == 0 else 'failed'),
                       exit_code=code, finished=datetime.now().isoformat())
    except Exception as exc:
        with LOCK:
            LOGS.append(f'Could not read progress: {exc}')
            RUN.update(state='failed', finished=datetime.now().isoformat())


def start_run(rescore_request=None):
    global PROCESS
    with LOCK:
        if RUN['state'] in ('running', 'stopping') or (PROCESS is not None and PROCESS.poll() is None):
            raise ValueError('A search is already running')
        config = json.loads((DATA / 'config.json').read_text())
        if config.get('ai_provider', 'codex') == 'codex':
            status = auth_status()
            if not status['ready']:
                raise ValueError(status['message'])
        env = dict(os.environ, JOBPIPE_DATA_DIR=str(DATA), PYTHONUNBUFFERED='1', PYTHONUTF8='1')
        command = [sys.executable, '-u', str(APP / 'jobpipe.py'), 'run'] if rescore_request is None else [sys.executable, '-u', str(APP / 'jobpipe.py'), 'rescore', str(rescore_request)]
        PROCESS = subprocess.Popen(command,
                                   cwd=APP, env=env, stdout=subprocess.PIPE,
                                   stderr=subprocess.STDOUT, text=True, encoding='utf-8', errors='replace',
                                   start_new_session=True)
        LOGS.clear()
        RUN.update(mode='rescore' if rescore_request else 'search', dedup=None, counts=None, funnel=None, state='running', started=datetime.now().isoformat(), finished=None, exit_code=None)
        threading.Thread(target=watch, args=(PROCESS,), daemon=True).start()


def stop_run():
    with LOCK:
        if PROCESS is not None and PROCESS.poll() is None:
            RUN['state'] = 'stopping'
            try:
                if os.name == 'posix':
                    os.killpg(PROCESS.pid, signal.SIGTERM)
                else:
                    PROCESS.terminate()
            except ProcessLookupError:
                pass


def auth_status():
    config = json.loads((DATA / 'config.json').read_text())
    try:
        result = subprocess.run([runtime_support.codex_command(config), 'login', 'status'],
                                capture_output=True, text=True, encoding='utf-8', timeout=10)
        ready = result.returncode == 0
        return {'ready': ready, 'message': 'Codex is connected' if ready else 'Connect Codex in Settings before starting a search.'}
    except OSError:
        return {'ready': False, 'message': 'Codex cannot start. Run Installation checks in Preferences; use install.py for native setup or rebuild Docker.'}
    except subprocess.TimeoutExpired:
        return {'ready': False, 'message': 'Codex status check timed out. Try again.'}


def job_cv_context(job_id):
    if not isinstance(job_id, str) or not job_id or len(job_id) > 500:
        raise ValueError('Choose a job first.')
    with connect() as con:
        row = con.execute('SELECT id,title,company,location FROM jobs WHERE id=?', (job_id,)).fetchone()
        if not row:
            raise FileNotFoundError('Job not found')
        job = dict(row)
        descriptions = []
        for item in con.execute('SELECT payload FROM job_sources WHERE job_id=?', (job_id,)):
            try:
                payload = json.loads(item[0])
                description = payload.get('description')
                if isinstance(description, str) and description.strip():
                    descriptions.append(description)
            except (ValueError, AttributeError):
                pass
        job['description'] = max(descriptions, key=len, default='')
        saved = con.execute('SELECT cv,revision,base_fingerprint,updated_at FROM job_cvs WHERE job_id=?', (job_id,)).fetchone()
    return job, dict(saved) if saved else None


def load_job_cv(job_id, from_base=False):
    job, saved = job_cv_context(job_id)
    base = cv_source.active_markdown(DATA)
    fingerprint = hashlib.sha256(base.encode()).hexdigest()
    if saved and not from_base:
        return dict(saved, saved=True, origin='saved job CV', base_changed=saved['base_fingerprint'] != fingerprint,
                    description_available=bool(job['description']))
    origin, text = 'base CV', base
    return {'cv': text, 'revision': saved['revision'] if saved else 0, 'base_fingerprint': fingerprint,
            'updated_at': saved['updated_at'] if saved else None, 'saved': False, 'origin': origin,
            'base_changed': False, 'description_available': bool(job['description'])}


def job_rows(query):
    conditions, params = ["id NOT IN (SELECT duplicate_id FROM duplicate_links)", "id NOT IN (SELECT job_id FROM feedback WHERE decision='dismissed')"], []
    if query.get('review', ['0'])[0] != '1' and query.get('status', [''])[0] in ('shortlisted', 'applied', 'skipped', 'low_score', 'needs_review'):
        conditions.append('status=?'); params.append(query['status'][0])
    if query.get('due', [''])[0] == '1':
        conditions.append("status='applied' AND follow_up_at<=?")
        params.append(datetime.now().isoformat(timespec='seconds'))
    search = query.get('q', [''])[0][:200]
    if search:
        conditions.append('(title LIKE ? OR company LIKE ? OR location LIKE ?)')
        params.extend(['%' + search + '%'] * 3)
    if query.get('review', ['0'])[0] == '1':
        conditions.append("status IN ('shortlisted','needs_review')")
    where = ' WHERE ' + ' AND '.join(conditions) if conditions else ''
    offset = max(0, min(100000, int(query.get('offset', ['0'])[0])))
    config = json.loads((DATA / 'config.json').read_text())
    limit = config.get('review_limit', 10) if query.get('review', ['0'])[0] == '1' else 100
    with connect() as con:
        total = con.execute('SELECT count(*) FROM jobs' + where, params).fetchone()[0]
        rows = con.execute('SELECT id,title,company,location,url,score,status,analysis,found_at,applied_at,follow_up_at FROM jobs' + where + ' ORDER BY score DESC, found_at DESC LIMIT ? OFFSET ?', [*params, limit, offset]).fetchall()
    current_cv = hashlib.sha256(cv_source.active_markdown(DATA).encode()).hexdigest()
    result = []
    for row in rows:
        item = dict(row)
        try:
            item['analysis'] = json.loads(item['analysis'] or '{}')
        except json.JSONDecodeError:
            item['analysis'] = {}
        with connect() as con:
            item['sources'] = [dict(r) for r in con.execute(
                'SELECT source_id,url FROM job_sources WHERE job_id=?', (item['id'],))]
        item['cv_match'] = 'current' if item['analysis'].get('cv_fingerprint') == current_cv else 'older or unknown'
        result.append(item)
    return {'jobs': result, 'total': total, 'limit': limit, 'offset': offset}


class LocalServer(ThreadingHTTPServer):
    def server_bind(self):
        # A loopback dashboard doesn't need reverse DNS; broken host DNS must not delay startup.
        TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, value, status=200, content_type='application/json; charset=utf-8', filename=None):
        body = json.dumps(value, ensure_ascii=False).encode() if isinstance(value, (dict, list)) else value
        self.send_response(status)
        self.send_header('Content-Type', content_type)
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Content-Security-Policy', "default-src 'self'; script-src 'self'; style-src 'self'; connect-src 'self'; img-src 'self' data:; object-src 'none'; base-uri 'none'; frame-ancestors 'none'")
        if filename:
            self.send_header('Content-Disposition', 'attachment; filename="' + filename + '"')
        self.end_headers()
        self.wfile.write(body)

    def guard(self, mutate=False):
        host = self.headers.get('Host', '')
        hostname = host.split(':')[0]
        if hostname not in ('localhost', '127.0.0.1'):
            self.reply({'error': 'Open this dashboard using localhost.'}, 403); return False
        if mutate and (self.headers.get('X-Jobpipe') != '1' or self.headers.get('Content-Type', '').split(';')[0] != 'application/json'):
            self.reply({'error': 'Invalid dashboard request'}, 403); return False
        origin = self.headers.get('Origin')
        if origin and origin != 'http://' + host:
            self.reply({'error': 'Requests must come from this dashboard'}, 403); return False
        return True

    def do_GET(self):
        if not self.guard(): return
        parsed = urlsplit(self.path)
        query = parse_qs(parsed.query)
        try:
            if parsed.path == '/api/boards':
                config = json.loads((DATA / 'config.json').read_text())
                return self.reply({**config.get('boards', {}), 'suggested_boards': sources.SUGGESTED_BOARDS, 'target_countries': config.get('target_countries', []), 'custom_sources': config.get('custom_sources', []), 'websites': [
                    dict(id=key, **value, enabled=key in config.get('website_sources', []))
                    for key, value in websites.SITES.items()]})
            if parsed.path == '/api/gmail':
                return self.reply(gmail_alerts.status(DATA))
            if parsed.path == '/api/gmail/callback':
                state = query.get('state', [''])[0]
                with LOCK:
                    pending = GMAIL_PENDING.pop(state, None)
                if not pending or time.monotonic() > pending[2]:
                    raise ValueError('Google sign-in expired. Start again from Job alerts.')
                redirect, verifier, _ = pending
                if redirect != 'http://' + self.headers['Host'] + parsed.path:
                    raise ValueError('Google sign-in returned to a different dashboard address.')
                code = query.get('code', [''])[0]
                if not code:
                    raise ValueError('Google sign-in was canceled. Return to Job alerts to retry.')
                gmail_alerts.connect_account(DATA, redirect, code, verifier)
                self.send_response(303)
                self.send_header('Location', '/#alerts')
                self.send_header('Referrer-Policy', 'no-referrer')
                self.send_header('Cache-Control', 'no-store')
                self.end_headers()
                return
            if parsed.path == '/api/health':
                return self.reply({'ok': True})
            if parsed.path == '/api/jobs':
                return self.reply(job_rows(query))
            if parsed.path == '/api/stats':
                with connect() as con:
                    counts = {r[0]: r[1] for r in con.execute('SELECT status,count(*) FROM jobs GROUP BY status')}
                    due = con.execute("SELECT count(*) FROM jobs WHERE status='applied' AND follow_up_at<=?", (datetime.now().isoformat(),)).fetchone()[0]
                with connect() as con:
                    pending = con.execute('SELECT count(*) FROM candidates WHERE id NOT IN (SELECT id FROM jobs)').fetchone()[0] if con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='candidates'").fetchone() else 0
                return self.reply({'counts': counts, 'due': due, 'total': sum(counts.values()), 'pending': pending})
            if parsed.path == '/api/run':
                with LOCK: snapshot = dict(RUN, logs=list(LOGS))
                if snapshot['state'] == 'idle' and (DATA / 'last-search.json').exists():
                    snapshot['funnel'] = json.loads((DATA / 'last-search.json').read_text())
                    snapshot['funnel_saved'] = True
                return self.reply(snapshot)
            if parsed.path == '/api/auth/login':
                return self.reply(codex_login.snapshot())
            if parsed.path == '/api/setup':
                config = json.loads((DATA / 'config.json').read_text())
                return self.reply(runtime_support.diagnostics(DATA, config))
            if parsed.path == '/api/auth':
                return self.reply(auth_status())
            if parsed.path == '/api/settings':
                cv = cv_source.load(DATA)
                return self.reply({'config': json.loads((DATA / 'config.json').read_text()),
                                   'cv': cv['source'], 'cv_format': cv['format']})
            if parsed.path == '/api/job-cv':
                return self.reply(load_job_cv(query.get('id', [''])[0], query.get('base', ['0'])[0] == '1'))
            if parsed.path == '/api/draft':
                job_id = query.get('id', [''])[0]
                with connect() as con:
                    if not con.execute('SELECT id FROM jobs WHERE id=?', (job_id,)).fetchone():
                        raise FileNotFoundError('Job not found')
                name = re.sub(r'[^a-zA-Z0-9_-]+', '-', job_id)[:80]
                target = DATA / 'output' / name / 'application.md'
                text = target.read_text(encoding='utf-8') if target.is_file() else ''
                with connect() as con:
                    has_job_cv = bool(con.execute('SELECT 1 FROM job_cvs WHERE job_id=?', (job_id,)).fetchone())
                return self.reply({'text': text, 'has_job_cv': has_job_cv})
            if parsed.path == '/api/export':
                stream = io.StringIO(newline='')
                writer = csv.writer(stream)
                writer.writerow(['id', 'score', 'title', 'company', 'url', 'status', 'visa_in_posting', 'summary', 'gaps'])
                with connect() as con:
                    rows = con.execute("SELECT * FROM jobs WHERE status IN ('shortlisted','applied') ORDER BY score DESC").fetchall()
                for row in rows:
                    a = json.loads(row['analysis'] or '{}')
                    writer.writerow([row['id'], row['score'], row['title'], row['company'], row['url'], row['status'], a.get('visa_hint', ''), a.get('summary', ''), '; '.join(a.get('gaps', []))])
                return self.reply(stream.getvalue().encode('utf-8'), content_type='text/csv; charset=utf-8', filename='review.csv')
            static = {'/': 'index.html', '/app.js': 'app.js', '/style.css': 'style.css'}.get(parsed.path)
            if static:
                return self.reply((WEB / static).read_bytes(), content_type=mimetypes.guess_type(static)[0] + '; charset=utf-8')
            self.reply({'error': 'Not found'}, 404)
        except FileNotFoundError as exc:
            self.reply({'error': str(exc)}, 404)
        except (ValueError, TypeError) as exc:
            self.reply({'error': str(exc)}, 400)
        except Exception:
            traceback.print_exc()
            self.reply({'error': 'Could not read local data. Check the dashboard logs.'}, 500)

    def do_POST(self):
        if not self.guard(mutate=True): return
        try:
            size = int(self.headers.get('Content-Length', '0'))
            if not 0 < size <= 700000: raise ValueError('Request is empty or too large')
            body = json.loads(self.rfile.read(size))
            if not isinstance(body, dict): raise ValueError('Expected an object')
            path = urlsplit(self.path).path
            if path == '/api/search/recheck':
                import fcntl
                with LOCK:
                    if RUN['state'] in ('running', 'stopping'):
                        raise ValueError('Wait for the active search to finish before rechecking filters.')
                    with (DATA / '.search.lock').open('a') as search_lock:
                        try:
                            fcntl.flock(search_lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                        except BlockingIOError:
                            raise ValueError('Another search is using this data folder.') from None
                        config = json.loads((DATA / 'config.json').read_text())
                        with connect() as con:
                            result = search_rank.reconsider(con, config)
                return self.reply(result)
            if path == '/api/feedback':
                job_id, decision, reason = body.get('id'), body.get('decision'), body.get('reason', '')
                if not isinstance(job_id, str) or decision not in ('interested', 'dismissed', 'clear') or not isinstance(reason, str) or len(reason) > 500:
                    raise ValueError('Invalid feedback')
                with connect() as con:
                    if not con.execute('SELECT 1 FROM jobs WHERE id=?', (job_id,)).fetchone():
                        raise ValueError('Job not found')
                    if decision == 'clear':
                        con.execute('DELETE FROM feedback WHERE job_id=?', (job_id,))
                    else:
                        con.execute('INSERT OR REPLACE INTO feedback VALUES(?,?,?,?)',
                                    (job_id, decision, reason, datetime.now().isoformat()))
                return self.reply({'ok': True})
            if path == '/api/rescore/preview':
                with LOCK:
                    if RUN['state'] in ('running', 'stopping'):
                        raise ValueError('Wait for the current search to finish.')
                    ids = body.get('ids')
                    if ids is not None and (not isinstance(ids, list) or not ids or len(ids) > 200 or any(not isinstance(x, str) for x in ids)):
                        raise ValueError('Choose up to 200 job IDs.')
                    cfg = json.loads((DATA / 'config.json').read_text())
                    cv = cv_source.active_markdown(DATA)
                    jobs, unavailable = [], 0
                    with connect() as con:
                        rows = con.execute("SELECT * FROM jobs WHERE status != 'applied' AND id NOT IN (SELECT duplicate_id FROM duplicate_links) AND id NOT IN (SELECT job_id FROM feedback WHERE decision='dismissed') ORDER BY score DESC,id").fetchall()
                        for row in rows:
                            if ids is not None and row['id'] not in ids:
                                continue
                            if ids is None:
                                try:
                                    if json.loads(row['analysis'] or '{}').get('cv_fingerprint') == hashlib.sha256(cv.encode()).hexdigest():
                                        continue
                                except (ValueError, AttributeError):
                                    pass
                            candidates = [json.loads(x[0]) for x in con.execute('SELECT payload FROM job_sources WHERE job_id=?', (row['id'],))]
                            candidates = [x for x in candidates if isinstance(x.get('description'), str) and x['description'].strip()]
                            if not candidates:
                                unavailable += 1
                                continue
                            jobs.append(dict(max(candidates, key=lambda x: len(x['description'])), id=row['id']))
                    jobs = jobs[:cfg.get('max_llm_jobs_per_run', 20)]
                    if not jobs:
                        raise ValueError('No eligible jobs have saved descriptions. Applied and dismissed jobs are excluded; older jobs may need their full description imported again.')
                    token = secrets.token_urlsafe(24)
                    RESCORE_PLANS.clear()
                    RESCORE_PLANS[token] = {'jobs': jobs, 'cv_fingerprint': hashlib.sha256(cv.encode()).hexdigest(), 'expires': time.monotonic()+300}
                    return self.reply({'token': token, 'count': len(jobs), 'unavailable': unavailable,
                                       'jobs': [{'id': x['id'], 'title': x['title']} for x in jobs]})
            if path == '/api/rescore/start':
                with LOCK:
                    token = body.get('token')
                    if not isinstance(token, str):
                        raise ValueError('Preview rescoring first.')
                    plan = RESCORE_PLANS.pop(token, None)
                    if not plan or plan['expires'] < time.monotonic():
                        raise ValueError('Preview expired. Preview again.')
                    cv = cv_source.active_markdown(DATA)
                    if hashlib.sha256(cv.encode()).hexdigest() != plan['cv_fingerprint']:
                        raise ValueError('CV changed. Preview again before spending AI allowance.')
                    request = DATA / ('.rescore-' + uuid.uuid4().hex + '.json')
                    atomic_write(request, json.dumps(plan))
                    try:
                        start_run(request)
                    except Exception:
                        request.unlink(missing_ok=True)
                        raise
                    return self.reply({'ok': True}, 202)
            if path in ('/api/auth/login', '/api/auth/cancel', '/api/auth/logout'):
                with LOCK:
                    if RUN['state'] in ('running', 'stopping'):
                        raise ValueError('Wait for the search to finish before changing sign-in.')
                    config = json.loads((DATA / 'config.json').read_text())
                    command = runtime_support.codex_command(config)
                    if path == '/api/auth/login':
                        return self.reply(codex_login.start(command, APP, lambda: auth_status()['ready']), 202)
                    codex_login.cancel()
                    if path == '/api/auth/logout':
                        try:
                            result = subprocess.run([command, 'logout'], capture_output=True, timeout=15)
                        except (OSError, subprocess.TimeoutExpired):
                            raise ValueError('Could not disconnect Codex. Try again.') from None
                        if result.returncode:
                            raise ValueError('Codex logout failed. Try again.')
                    return self.reply({'ok': True})
            if path == '/api/agents/test':
                from ai_provider import ask_ai, validate_score, SCORE_SCHEMA, STAGES, agent_stamp
                from cv_review import review
                cfg = validate_config(body.get('config', {}))
                stage, sample = body.get('stage'), body.get('sample')
                if stage not in STAGES or not isinstance(sample, str) or not sample.strip() or len(sample) > 20000:
                    raise ValueError('Choose a stage and provide up to 20000 characters of sample input.')
                try:
                    if stage.startswith('cv_'):
                        action = {'cv_score': 'score', 'cv_edit': 'suggest', 'cv_natural': 'natural'}[stage]
                        result = review(cfg, action, sample, 'md')
                    elif stage == 'scoring':
                        from jobpipe import SCORE_SYS
                        result = validate_score(json.loads(ask_ai(cfg, SCORE_SYS, sample, schema=SCORE_SCHEMA, stage=stage)))
                    else:
                        # Preview is explanatory only; production still uses its stricter stage contract.
                        result = {'preview': ask_ai(cfg, 'Preview this stage using the supplied sample. Use only supplied facts. '
                            'For evidence quote exact supporting passages; for drafting write an application draft. '
                            'Do not use tools or invent facts.', sample, stage=stage)}
                except (RuntimeError, OSError) as exc:
                    return self.reply({'error': str(exc)}, 502)
                return self.reply({'result': result, 'agent': agent_stamp(cfg, stage)})
            if path in ('/api/job-cv/save', '/api/job-cv/generate', '/api/job-cv/download'):
                job_id = body.get('id')
                try:
                    job, saved = job_cv_context(job_id)
                except FileNotFoundError:
                    return self.reply({'error': 'Job not found'}, 404)
                text = cv_source.as_markdown(body.get('cv'), 'md')
                if path.endswith('/download'):
                    from cv_pdf import render
                    name = re.sub(r'[^a-zA-Z0-9_-]+', '-', job_id)[:50]
                    return self.reply(render(text), content_type='application/pdf', filename=f'job-cv-{name}.pdf')
                if path.endswith('/generate'):
                    with LOCK:
                        if job_id in JOB_CV_BUSY:
                            raise ValueError('A CV proposal is already being generated for this job.')
                        config = json.loads((DATA / 'config.json').read_text(encoding='utf-8'))
                        JOB_CV_BUSY.add(job_id)
                    try:
                        from cv_review import tailor_job_cv
                        result = tailor_job_cv(config, text, job, body.get('prompt', ''))
                    except (RuntimeError, OSError) as error:
                        return self.reply({'error': str(error)}, 502)
                    finally:
                        with LOCK:
                            JOB_CV_BUSY.discard(job_id)
                    return self.reply(result)
                revision, fingerprint = body.get('revision'), body.get('base_fingerprint')
                if type(revision) is not int or revision < 0 or not isinstance(fingerprint, str) or not re.fullmatch(r'[a-f0-9]{64}', fingerprint):
                    raise ValueError('Reload this job CV before saving.')
                with LOCK:
                    with connect() as con:
                        current = con.execute('SELECT revision FROM job_cvs WHERE job_id=?', (job_id,)).fetchone()
                        if (current[0] if current else 0) != revision:
                            return self.reply({'error': 'This job CV changed in another window. Reopen it before saving; your current text has not been overwritten.'}, 409)
                        updated = datetime.now().isoformat(timespec='seconds')
                        con.execute('INSERT OR REPLACE INTO job_cvs VALUES(?,?,?,?,?)', (job_id,text,revision+1,fingerprint,updated))
                return self.reply({'ok': True, 'revision': revision+1, 'updated_at': updated})
            if path == '/api/cv/review':
                from cv_review import review
                config = json.loads((DATA / 'config.json').read_text(encoding='utf-8'))
                try:
                    result = review(config, body.get('action'), body.get('cv'), body.get('format'), body.get('prompt'))
                except (RuntimeError, OSError) as exc:
                    return self.reply({'error': str(exc)}, 502)
                return self.reply(result)
            if path == '/api/cv/download':
                from cv_pdf import render
                cv = cv_source.as_markdown(body.get('cv'), body.get('format'))
                return self.reply(render(cv), content_type='application/pdf', filename='my-cv.pdf')
            if path == '/api/cv/pdf':
                job_id = body.get('id')
                if not isinstance(job_id, str):
                    raise ValueError('Choose a job first.')
                with connect() as con:
                    if not con.execute('SELECT id FROM jobs WHERE id=?', (job_id,)).fetchone():
                        return self.reply({'error': 'Job not found'}, 404)
                with connect() as con:
                    saved_cv = con.execute('SELECT cv FROM job_cvs WHERE job_id=?', (job_id,)).fetchone()
                if saved_cv:
                    from cv_pdf import render
                    name = re.sub(r'[^a-zA-Z0-9_-]+', '-', job_id)[:80]
                    return self.reply(render(saved_cv[0]), content_type='application/pdf', filename=f'tailored-cv-{name}.pdf')
                name = re.sub(r'[^a-zA-Z0-9_-]+', '-', job_id)[:80]
                target = DATA / 'output' / name / 'application.md'
                if not target.is_file():
                    return self.reply({'error': 'This job has no tailored draft yet.'}, 404)
                from cv_pdf import render
                pdf = render(cv_source.active_markdown(DATA),
                             target.read_text(encoding='utf-8'))
                return self.reply(pdf, content_type='application/pdf',
                                  filename=f'tailored-cv-{name}.pdf')
            if path in ('/api/sources/test', '/api/sources/save', '/api/sources/toggle', '/api/sources/remove'):
                if path.endswith('/test'):
                    spec = websites.custom_spec(body.get('name'), body.get('url'))
                    try:
                        jobs, warnings = websites.fetch_custom(spec, DATA / '.source-cache', limit=3)
                    except Exception as error:
                        raise ValueError(f'Import test failed: {error}') from None
                    token = secrets.token_urlsafe(24)
                    with LOCK:
                        now = time.monotonic()
                        for key in list(SOURCE_PREVIEWS):
                            if SOURCE_PREVIEWS[key][1] < now:
                                del SOURCE_PREVIEWS[key]
                        if len(SOURCE_PREVIEWS) >= 50:
                            SOURCE_PREVIEWS.pop(next(iter(SOURCE_PREVIEWS)))
                        SOURCE_PREVIEWS[token] = (spec, now + 600)
                    return self.reply({'token': token, 'count': len(jobs), 'warnings': warnings,
                        'jobs': [{'title': j['title'], 'company': j['company'], 'location': j['location']} for j in jobs[:10]]})
                with LOCK:
                    config = json.loads((DATA / 'config.json').read_text())
                    selected = config.get('custom_sources', [])
                    if path.endswith('/save'):
                        token = body.get('token')
                        preview = SOURCE_PREVIEWS.get(token) if isinstance(token, str) else None
                        if not preview or preview[1] < time.monotonic():
                            raise ValueError('Test this source again before saving.')
                        spec = preview[0]
                        if len(selected) >= 20 and not any(s['id'] == spec['id'] for s in selected):
                            raise ValueError('You can save up to 20 custom sources.')
                        selected = [s for s in selected if s['id'] != spec['id']] + [spec]
                    else:
                        source_id = body.get('id')
                        if not any(s['id'] == source_id for s in selected):
                            raise ValueError('Source not found.')
                        if path.endswith('/remove'):
                            selected = [s for s in selected if s['id'] != source_id]
                        else:
                            if type(body.get('enabled')) is not bool:
                                raise ValueError('Choose whether to enable this source.')
                            selected = [dict(s, enabled=body['enabled']) if s['id'] == source_id else s for s in selected]
                    config['custom_sources'] = selected
                    atomic_write(DATA / 'config.json', json.dumps(config, indent=2) + '\n')
                    if path.endswith('/save'):
                        SOURCE_PREVIEWS.pop(token, None)
                return self.reply({'ok': True})
            if path in ('/api/websites/save', '/api/websites/preview'):
                site = body.get('id')
                if not isinstance(site, str) or site not in websites.SITES:
                    raise ValueError('Choose a supported website.')
                if path.endswith('/save'):
                    if type(body.get('enabled')) is not bool:
                        raise ValueError('Choose whether to enable this source.')
                    with LOCK:
                        config = json.loads((DATA / 'config.json').read_text())
                        selected = set(config.get('website_sources', []))
                        if body['enabled']:
                            selected.add(site)
                        else:
                            selected.discard(site)
                        config['website_sources'] = sorted(selected)
                        atomic_write(DATA / 'config.json', json.dumps(config, indent=2) + '\n')
                    return self.reply({'ok': True})
                try:
                    jobs, warnings = websites.fetch(site, DATA / '.source-cache', limit=3, countries=json.loads((DATA / 'config.json').read_text()).get('target_countries'))
                except Exception as error:
                    raise ValueError(f'Could not import: {error}') from None
                return self.reply({'count': len(jobs), 'warnings': warnings,
                    'jobs': [{'title': j['title'], 'location': j['location']} for j in jobs[:10]]})
            if path in ('/api/boards/preview', '/api/boards/save', '/api/boards/remove'):
                link = body.get('url')
                if not isinstance(link, str) or len(link) > 2048:
                    raise ValueError('Enter a job board URL.')
                kind, slug = sources.parse_board(link)
                if path.endswith('/remove'):
                    with LOCK:
                        config = json.loads((DATA / 'config.json').read_text())
                        boards = config.setdefault('boards', {})
                        boards[kind] = [item for item in boards.get(kind, []) if item != slug]
                        atomic_write(DATA / 'config.json', json.dumps(config, indent=2) + '\n')
                    return self.reply({'ok': True})
                try:
                    jobs = getattr(sources, kind)(slug, [''])
                except Exception:
                    raise ValueError('Could not load this public board. Check its URL or use Add a posting.') from None
                if path.endswith('/save'):
                    with LOCK:
                        config = json.loads((DATA / 'config.json').read_text())
                        boards = config.setdefault('boards', {})
                        items = boards.setdefault(kind, [])
                        if slug not in items:
                            items.append(slug)
                            atomic_write(DATA / 'config.json', json.dumps(config, indent=2) + '\n')
                return self.reply({'count': len(jobs), 'jobs': [
                    {'title': job['title'], 'location': job['location']} for job in jobs[:10]
                ]})
            if path == '/api/gmail/setup':
                client = body.get('client')
                installed = client.get('installed') if isinstance(client, dict) else None
                if not isinstance(installed, dict) or any(
                    not isinstance(installed.get(key), str) or not installed[key].strip() or len(installed[key]) > 2000
                    for key in ('client_id', 'client_secret')):
                    raise ValueError('Upload the JSON downloaded for a Google OAuth Desktop app.')
                if not installed['client_id'].endswith('.apps.googleusercontent.com'):
                    raise ValueError('Invalid Google client ID.')
                with LOCK:
                    with gmail_alerts.database(DATA) as con:
                        if con.execute('SELECT 1 FROM accounts LIMIT 1').fetchone():
                            raise ValueError('Disconnect existing Gmail accounts before replacing the Google app.')
                    target = DATA / 'gmail-client.json'
                    temp = target.with_suffix('.json.tmp')
                    fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
                    with os.fdopen(fd, 'w') as stream:
                        json.dump({'installed': {key: installed[key] for key in ('client_id', 'client_secret')}}, stream)
                    os.chmod(temp, 0o600)
                    temp.replace(target)
                    GMAIL_PENDING.clear()
                return self.reply({'ok': True})
            if path == '/api/gmail/connect':
                redirect = 'http://' + self.headers['Host'] + '/api/gmail/callback'
                state, verifier = secrets.token_urlsafe(32), secrets.token_urlsafe(48)
                url = gmail_alerts.authorize(DATA, redirect, state, verifier)
                with LOCK:
                    now = time.monotonic()
                    for key in list(GMAIL_PENDING):
                        if GMAIL_PENDING[key][2] < now:
                            del GMAIL_PENDING[key]
                    GMAIL_PENDING[state] = (redirect, verifier, now + 600)
                return self.reply({'url': url})
            if path == '/api/gmail/sync':
                if not GMAIL_SYNC.acquire(blocking=False):
                    raise ValueError('An alert import is already running.')
                try:
                    return self.reply(gmail_alerts.sync(DATA))
                finally:
                    GMAIL_SYNC.release()
            if path == '/api/gmail/disconnect':
                with gmail_alerts.database(DATA) as con:
                    con.execute('DELETE FROM accounts WHERE email=?', (body.get('email'),))
                return self.reply({'ok': True})
            if path == '/api/gmail/description':
                description = body.get('description')
                if not isinstance(description, str) or not description.strip() or len(description) > 12000:
                    raise ValueError('Enter a job description of up to 12,000 characters.')
                with gmail_alerts.database(DATA) as con:
                    changed = con.execute("UPDATE leads SET description=? WHERE id=? AND description=''",
                                          (description.strip(), body.get('id'))).rowcount
                if not changed:
                    raise ValueError('This alert is already ready or was removed.')
                return self.reply({'ok': True})
            if path == '/api/run/start':
                start_run(); return self.reply({'ok': True}, 202)
            if path == '/api/run/stop':
                stop_run(); return self.reply({'ok': True})
            if path == '/api/settings':
                with LOCK:
                    if RUN['state'] in ('running', 'stopping'): raise ValueError('Wait for the search to finish before changing settings')
                    cfg = validate_config(body.get('config', {}))
                    cv = body.get('cv')
                    cv_format = body.get('cv_format', 'md')
                    if cv is not None:
                        cv_source.as_markdown(cv, cv_format)
                    if 'config' in body:
                        atomic_write(DATA / 'config.json', json.dumps(cfg, ensure_ascii=False, indent=2) + '\n')
                    if cv is not None:
                        atomic_write(DATA / 'cv-source.json', json.dumps(
                            {'format': cv_format, 'source': cv}, ensure_ascii=False) + '\n')
                return self.reply({'ok': True})
            if path == '/api/inbox':
                fields = {}
                for key in ('title', 'company', 'url', 'description'):
                    value = body.get(key, '')
                    if not isinstance(value, str): raise ValueError('Posting fields must be text')
                    fields[key] = value.strip()
                if not fields['title'] or not fields['description']: raise ValueError('Add a title and job description')
                if fields['url'] and urlsplit(fields['url']).scheme not in ('http', 'https'): raise ValueError('Use an http or https posting link')
                if any('\n' in fields[key] or '|' in fields[key] for key in ('title', 'company', 'url')): raise ValueError('Title, company and link must each fit on one line without |')
                file = DATA / 'inbox' / (uuid.uuid4().hex + '.txt')
                atomic_write(file, f"{fields['title']} | {fields['company']} | {fields['url']}\n{fields['description']}\n")
                return self.reply({'ok': True}, 201)
            if path == '/api/applied':
                job_id = body.get('id')
                if not isinstance(job_id, str): raise ValueError('Choose a job')
                now = datetime.now()
                with LOCK, connect() as con:
                    if RUN['state'] in ('running', 'stopping') and RUN.get('mode') == 'rescore':
                        raise ValueError('Wait for rescoring to finish before marking applied.')
                    row = con.execute('SELECT status FROM jobs WHERE id=?', (job_id,)).fetchone()
                    if not row: raise ValueError('Job not found')
                    if row['status'] not in ('shortlisted', 'applied'): raise ValueError('Only shortlisted jobs can be marked applied')
                    if row['status'] != 'applied':
                        con.execute("UPDATE jobs SET status='applied',applied_at=?,follow_up_at=? WHERE id=?", (now.isoformat(timespec='seconds'), (now + timedelta(days=7)).isoformat(timespec='seconds'), job_id))
                return self.reply({'ok': True})
            self.reply({'error': 'Not found'}, 404)
        except (ValueError, TypeError, json.JSONDecodeError) as exc:
            self.reply({'error': str(exc)}, 400)
        except Exception:
            traceback.print_exc()
            self.reply({'error': 'Could not save this change. Check the dashboard logs.'}, 500)


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--host', default='127.0.0.1')
    parser.add_argument('--port', type=int, default=8787)
    args = parser.parse_args()
    try:
        init_data()
    except (OSError, sqlite3.Error, ValueError) as error:
        parser.exit(1, f'Jobpipe could not initialize its data folder: {error}\nUse the default Docker data volume, or set JOBPIPE_DATA_DIR to a writable folder.\n')
    server = LocalServer((args.host, args.port), Handler)
    signal.signal(signal.SIGTERM, lambda *_: threading.Thread(target=server.shutdown, daemon=True).start())
    print(f'Jobpipe dashboard: http://localhost:{args.port}', flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        stop_run()
        server.server_close()
