import http.client
import io
import json
import os
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
from http.server import ThreadingHTTPServer

import server


class DashboardTests(unittest.TestCase):
    def test_progress_monitor_recovers_concatenated_and_malformed_updates(self):
        counts = dict(found=60, passed=20, sent=3, shortlisted=1)
        funnel = dict(collected=60, unique_candidates=25, passed=20, selected_for_ai=20,
                      scored=2, failed=0, needs_review=0)
        lines = 'SEARCH_COUNTS ' + json.dumps(counts) + 'SEARCH_FUNNEL ' + json.dumps(funnel) + '\n'
        lines += 'SEARCH_COUNTS {broken json\n'
        lines += 'RECHECK_COUNTS {}\n'
        lines += 'SEARCH_COUNTS ' + json.dumps(dict(counts, sent=4)) + '\n'
        process = unittest.mock.MagicMock()
        process.stdout = io.StringIO(lines)
        def finish():
            self.assertEqual(server.RUN['state'], 'running')
            return 0
        process.wait.side_effect = finish
        with patch.dict(server.RUN, {'state':'running'}, clear=True):
            server.watch(process)
            self.assertEqual(server.RUN['state'], 'completed')
            self.assertEqual(server.RUN['exit_code'], 0)
            self.assertEqual(server.RUN['counts']['sent'], 4)
            self.assertEqual(server.RUN['funnel']['scored'], 2)
        self.assertTrue(any('still monitored' in line for line in server.LOGS))

    def test_pending_count_does_not_include_completed_jobs_left_in_backlog(self):
        with server.connect() as con:
            con.execute('CREATE TABLE candidates(id TEXT PRIMARY KEY,payload TEXT NOT NULL)')
            con.execute("INSERT INTO jobs(id,title,status,score) VALUES('done','Engineer','shortlisted',85)")
            con.executemany('INSERT INTO candidates VALUES(?,?)', [('done','{}'),('waiting','{}')])
        self.assertEqual(self.request('/api/stats')[1]['pending'], 1)

    def test_monitor_error_cannot_start_a_duplicate_worker(self):
        process = unittest.mock.MagicMock()
        process.poll.return_value = None
        with patch.object(server, 'PROCESS', process), patch.dict(server.RUN, {'state':'failed'}), patch('server.subprocess.Popen') as launch:
            with self.assertRaisesRegex(ValueError, 'already running'):
                server.start_run()
            launch.assert_not_called()

    def test_country_and_language_preferences_validation(self):
        changes = dict(target_countries=['de', 'nl'], english_only=True,
                       exclude_dutch_required=True, language_unknown_policy='review')
        self.assertEqual(self.request('/api/settings', {'config': changes})[0], 200)
        saved = self.request('/api/settings')[1]['config']
        for key, value in changes.items():
            self.assertEqual(saved[key], value)
        for invalid in ({'target_countries': ['zz']}, {'target_countries': ['nl', 'nl']}, {'target_countries': [None]}, {'english_only': 'yes'}, {'language_unknown_policy': 'guess'}):
            self.assertEqual(self.request('/api/settings', {'config': invalid})[0], 400)
        with patch('websites.fetch', return_value=([dict(title='Engineer', location='Amsterdam')], [])) as fetch:
            self.assertEqual(self.request('/api/websites/preview', {'id': 'nextleveljobs'})[0], 200)
            self.assertEqual(fetch.call_args.kwargs['countries'], ['de', 'nl'])

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.data_patch = patch.object(server, 'DATA', self.root)
        self.data_patch.start()
        server.init_data()
        server.RUN.update(state='idle', started=None, finished=None, exit_code=None)
        server.LOGS.clear()
        self.http = server.LocalServer(('127.0.0.1', 0), server.Handler)
        self.thread = threading.Thread(target=self.http.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        server.stop_run()
        self.http.shutdown()
        self.http.server_close()
        self.data_patch.stop()
        self.temp.cleanup()

    def request(self, path, body=None, headers=None):
        conn = http.client.HTTPConnection('127.0.0.1', self.http.server_port, timeout=15)
        hdrs = {'Content-Type': 'application/json', 'X-Jobpipe': '1'} if body is not None else {}
        hdrs.update(headers or {})
        try:
            conn.request('POST' if body is not None else 'GET', path,
                         body=json.dumps(body) if body is not None else None, headers=hdrs)
            response = conn.getresponse()
            status, raw = response.status, response.read()
        finally:
            conn.close()
        return status, json.loads(raw) if raw.startswith(b'{') else raw

    def test_website_sources_save_and_preview(self):
        original = json.loads((self.root / 'config.json').read_text())
        self.assertEqual(len(self.request('/api/boards')[1]['websites']), 4)
        self.assertEqual(self.request('/api/websites/save', {'id': 'devjobs', 'enabled': True})[0], 200)
        saved = json.loads((self.root / 'config.json').read_text())
        self.assertEqual(saved.pop('website_sources'), ['devjobs'])
        self.assertEqual(saved, original)
        self.assertEqual(self.request('/api/websites/save', {'id': 'https://localhost', 'enabled': True})[0], 400)
        with patch('websites.fetch', side_effect=ValueError('Browser verification required')):
            status, data = self.request('/api/websites/preview', {'id': 'devjobs'})
            self.assertEqual(status, 400)
            self.assertIn('verification', data['error'])
        self.assertEqual(self.request('/api/websites/save', {'id': 'devjobs', 'enabled': False})[0], 200)
        self.assertEqual(json.loads((self.root / 'config.json').read_text())['website_sources'], [])

    def test_custom_source_requires_test_and_persists_controls(self):
        original = json.loads((self.root / 'config.json').read_text())
        self.assertEqual(self.request('/api/sources/save', {'token': 'unverified'})[0], 400)
        job = dict(title='Engineer', company='Example', location='Berlin')
        with patch('websites.fetch_custom', return_value=([job], [])):
            status, data = self.request('/api/sources/test', {'name': 'My source', 'url': 'https://example.com/jobs'})
        self.assertEqual(status, 200)
        self.assertEqual(self.request('/api/sources/save', {'token': data['token']})[0], 200)
        config = json.loads((self.root / 'config.json').read_text())
        source = config.pop('custom_sources')[0]
        self.assertEqual(config, original)
        self.assertEqual(self.request('/api/sources/save', {'token': data['token']})[0], 400)
        self.assertEqual(self.request('/api/sources/toggle', {'id': source['id'], 'enabled': False})[0], 200)
        self.assertFalse(self.request('/api/boards')[1]['custom_sources'][0]['enabled'])
        self.assertEqual(self.request('/api/sources/remove', {'id': source['id']})[0], 200)
        self.assertEqual(self.request('/api/boards')[1]['custom_sources'], [])

    def test_prompted_cv_edits_and_natural_wording(self):
        source = '# Experience\nBuilt APIs.'
        response = {'edits': [{'before': 'Built APIs.', 'after': 'Built Python APIs.', 'reason': 'Uses supplied detail'}]}
        request = {'cv': source, 'format': 'md', 'action': 'rewrite', 'prompt': 'Add this fact: the APIs used Python.'}
        original = (self.root / 'cv.md').read_text()
        with patch('cv_review.ask_ai', return_value=json.dumps(response)) as ai:
            result = self.request('/api/cv/review', request)
            self.assertEqual(result[0], 200)
            self.assertEqual(len(result[1]['edits']), 1)
            self.assertIn('APIs used Python', ai.call_args.args[2])
        self.assertEqual((self.root / 'cv.md').read_text(), original)
        self.assertEqual(self.request('/api/cv/review', dict(request, prompt=''))[0], 400)
        with patch('cv_review.ask_ai', return_value=json.dumps(response)) as ai:
            self.assertEqual(self.request('/api/cv/review', dict(request, action='natural'))[0], 200)
            self.assertIn('natural', ai.call_args.args[1])
            self.assertNotIn('APIs used Python', ai.call_args.args[2])
        unsafe = {'edits': [{'before': 'Not in CV', 'after': 'Invented', 'reason': 'Bad anchor'}]}
        with patch('cv_review.ask_ai', return_value=json.dumps(unsafe)):
            self.assertEqual(self.request('/api/cv/review', request)[1]['edits'], [])

    def test_agent_library_assignments_and_preview(self):
        agent = {'id': 'editor', 'name': 'Editor', 'instructions': 'Use concise wording.',
                 'provider': 'inherit', 'model': '', 'version': 1}
        cfg = {'agents': [agent], 'agent_assignments': {'cv_edit': 'editor'}}
        self.assertEqual(self.request('/api/settings', {'config': cfg})[0], 200)
        changed = dict(agent, instructions='Use clear wording.')
        self.assertEqual(self.request('/api/settings', {'config': dict(cfg, agents=[changed])})[0], 200)
        saved = self.request('/api/settings')[1]['config']
        self.assertEqual(saved['agents'][0]['version'], 2)
        self.assertEqual(self.request('/api/settings', {'config': {'agent_assignments': {'scoring': 'missing'}}})[0], 400)
        with patch('cv_review.ask_ai', return_value=json.dumps({'edits': []})):
            result = self.request('/api/agents/test', {'stage': 'cv_edit', 'sample': '# CV\nBuilt APIs.'})
        self.assertEqual(result[0], 200)
        self.assertEqual(result[1]['agent']['id'], 'editor')
        self.assertEqual(self.request('/api/agents/test', {'stage': 'bad', 'sample': 'CV'})[0], 400)

    def test_codex_device_login_routes(self):
        import codex_login
        self.assertEqual(self.request('/api/auth/login')[0], 200)
        with patch('codex_login.start', return_value={'state': 'starting'}) as start:
            self.assertEqual(self.request('/api/auth/login', {})[0], 202)
            self.assertTrue(start.called)
        with patch('codex_login.cancel') as cancel:
            self.assertEqual(self.request('/api/auth/cancel', {})[0], 200)
            cancel.assert_called_once()
        with patch('codex_login.cancel'), patch('server.subprocess.run') as run:
            run.return_value.returncode = 0
            self.assertEqual(self.request('/api/auth/logout', {})[0], 200)

    def test_installation_checks_do_not_invoke_ai(self):
        with patch('runtime_support.cli_check', return_value={'ok': False, 'message': 'Missing required CLI feature'}), patch('ai_provider.ask_ai') as ai:
            status, result = self.request('/api/setup')
        self.assertEqual(status, 200)
        self.assertFalse(result['ok'])
        self.assertIn('Missing required CLI feature', str(result['checks']))
        ai.assert_not_called()

    def test_rescore_preview_and_cv_change_guard(self):
        with server.connect() as con:
            con.execute("INSERT INTO jobs(id,title,status,score) VALUES('rescore-one','Engineer','shortlisted',85)")
            con.execute("INSERT INTO job_sources VALUES(?,?,?,?,?)", ('source-one', 'rescore-one', 'https://example.com/1', None,
                        json.dumps(dict(id='source-one', title='Engineer', company='Example', location='Berlin', url='https://example.com/1', description='Python engineering'))))
        code, plan = self.request('/api/rescore/preview', {'ids': ['rescore-one']})
        self.assertEqual(code, 200)
        self.assertEqual(plan['count'], 1)
        self.request('/api/settings', {'cv': '# Changed CV'})
        self.assertEqual(self.request('/api/rescore/start', {'token': plan['token']})[0], 400)
        with server.connect() as con:
            con.execute("UPDATE jobs SET status='applied' WHERE id='rescore-one'")
        self.assertEqual(self.request('/api/rescore/preview', {'ids': ['rescore-one']})[0], 400)

    def test_download_editor_cv_pdf_without_saving(self):
        original = (self.root / 'cv.md').read_text()
        status, pdf = self.request('/api/cv/download', {'cv': '# My Name\n## Experience\n- Built APIs.', 'format': 'md'})
        self.assertEqual(status, 200)
        self.assertTrue(pdf.startswith(b'%PDF'))
        self.assertEqual((self.root / 'cv.md').read_text(), original)
        status, pdf = self.request('/api/cv/download', {'cv': r'\documentclass{article}\begin{document}My Name Software Engineer building useful applications\end{document}', 'format': 'tex'})
        self.assertEqual(status, 200)
        self.assertTrue(pdf.startswith(b'%PDF'))
        self.assertEqual(self.request('/api/cv/download', {'cv': '', 'format': 'md'})[0], 400)

    def test_gmail_ui_setup(self):
        self.assertEqual(self.request('/api/gmail/setup', {'client': {'web': {}}})[0], 400)
        client = {'installed': {'client_id': 'example.apps.googleusercontent.com', 'client_secret': 'fake-test-secret'}}
        self.assertEqual(self.request('/api/gmail/setup', {'client': client})[0], 200)
        path = self.root / 'gmail-client.json'
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.request('/api/gmail')[1]['configured'], True)
        with server.connect() as con:
            pass
        import gmail_alerts
        with gmail_alerts.database(self.root) as con:
            con.execute("INSERT INTO accounts(email,refresh) VALUES('test@example.com','fake')")
        self.assertEqual(self.request('/api/gmail/setup', {'client': client})[0], 400)

    def test_requirements_feedback_and_queue(self):
        import search_rank
        cfg = {'sponsorship_required': True}
        self.assertEqual(search_rank.eligibility({'description': 'We cannot sponsor visas'}, cfg)['status'], 'excluded')
        self.assertEqual(search_rank.eligibility({'description': 'A remote job'}, cfg)['status'], 'needs checking')
        self.assertEqual(self.request('/api/settings', {'config': {'unknown_policy': 'invalid'}})[0], 400)
        with server.connect() as con:
            con.execute("INSERT INTO jobs(id,title,status,score) VALUES('feedback-test','Engineer','shortlisted',90)")
        self.assertEqual(self.request('/api/feedback', {'id': 'feedback-test', 'decision': 'dismissed', 'reason': 'Wrong role'})[0], 200)
        self.assertEqual(self.request('/api/jobs')[1]['total'], 0)
        self.assertEqual(self.request('/api/feedback', {'id': 'feedback-test', 'decision': 'clear'})[0], 200)
        self.assertEqual(self.request('/api/jobs?review=1')[1]['total'], 1)
        self.assertEqual(self.request('/api/jobs?review=1')[1]['limit'], 10)

    def test_local_recheck_queues_without_ai_and_honors_running_search(self):
        job = dict(id='recover', title='TypeScript Developer', company='Example',
                   location='Berlin', url='https://example.com/recover', description='React and TypeScript services.')
        with server.connect() as con:
            con.execute("INSERT INTO jobs(id,title,score,status,analysis) VALUES('recover','TypeScript Developer',0,'skipped',?)", (json.dumps({'skip':'title outside preferred roles'}),))
            con.execute('INSERT INTO job_sources VALUES(?,?,?,?,?)', ('recover','recover',job['url'],None,json.dumps(job)))
        with patch('ai_provider.ask_ai') as ai:
            status, result = self.request('/api/search/recheck', {})
            self.assertEqual(status, 200)
            self.assertEqual(result['requeued'], 1)
            ai.assert_not_called()
        self.assertEqual(self.request('/api/stats')[1]['pending'], 1)
        self.assertEqual(self.request('/api/search/recheck', {})[1]['checked'], 0)
        server.RUN['state'] = 'running'
        self.assertEqual(self.request('/api/search/recheck', {})[0], 400)
        server.RUN['state'] = 'idle'

    def test_eligibility_review_filter_and_profile_validation(self):
        with server.connect() as con:
            for identity, status in (('ready','shortlisted'),('unknown','needs_review'),('sent','applied')):
                con.execute('INSERT INTO jobs(id,title,status,score) VALUES(?,?,?,85)',(identity,'Engineer',status))
        self.assertEqual(self.request('/api/jobs?status=needs_review')[1]['total'], 1)
        focused = self.request('/api/jobs?status=shortlisted&review=1')[1]
        self.assertEqual({j['id'] for j in focused['jobs']}, {'ready','unknown'})
        self.assertEqual(self.request('/api/settings', {'config': {'current_country':'Iran','authorized_countries':['NL'],'relocation_required':True}})[0], 200)
        for invalid in ({'current_country':'x'*81},{'authorized_countries':'NL'},{'relocation_required':'yes'}):
            self.assertEqual(self.request('/api/settings', {'config':invalid})[0], 400)

    def test_board_preview_save_and_remove(self):
        url = 'https://jobs.lever.co/example-board'
        listings = [{'title': 'Software Engineer', 'location': 'Berlin'}]
        with patch('sources.lever', return_value=listings) as fetch:
            self.assertEqual(self.request('/api/boards/preview', {'url': url}),
                             (200, {'count': 1, 'jobs': listings}))
            self.assertNotIn('example-board', self.request('/api/boards')[1]['lever'])
            for _ in range(2):
                self.assertEqual(self.request('/api/boards/save', {'url': url})[0], 200)
            self.assertEqual(self.request('/api/boards')[1]['lever'].count('example-board'), 1)
            self.assertEqual(self.request('/api/boards/remove', {'url': url})[0], 200)
            self.assertNotIn('example-board', self.request('/api/boards')[1]['lever'])
            self.assertEqual(self.request('/api/boards/preview',
                                          {'url': 'https://jobs.lever.co.evil.test/example'})[0], 400)
            self.assertEqual(fetch.call_count, 3)

    def test_job_cv_isolated_save_conflict_and_base_changes(self):
        self.seed()
        base = (self.root / 'cv.md').read_bytes()
        initial = self.request('/api/job-cv?id=one')[1]
        self.assertFalse(initial['saved'])
        body = dict(id='one', cv='# Candidate\nReal frontend experience', revision=0,
                    base_fingerprint=initial['base_fingerprint'])
        self.assertEqual(self.request('/api/job-cv/save', body)[0], 200)
        self.assertEqual(self.request('/api/job-cv/save', dict(body, cv='stale edit'))[0], 409)
        self.assertEqual(self.request('/api/job-cv?id=one')[1]['cv'], body['cv'])
        self.assertEqual((self.root / 'cv.md').read_bytes(), base)
        (self.root / 'cv.md').write_text('# Changed base CV')
        saved = self.request('/api/job-cv?id=one')[1]
        self.assertTrue(saved['base_changed'])
        self.assertEqual(saved['cv'], body['cv'])
        self.assertEqual(self.request('/api/job-cv?id=one&base=1')[1]['cv'], '# Changed base CV')
        self.assertEqual(self.request('/api/job-cv/save', dict(body,id='missing'))[0], 404)
        with patch('cv_pdf.render', return_value=b'%PDF-synthetic') as render:
            self.assertEqual(self.request('/api/cv/pdf', {'id':'one'})[0], 200)
            render.assert_called_once_with(body['cv'])
        with patch('cv_pdf.render', return_value=b'%PDF-synthetic') as render:
            self.assertEqual(self.request('/api/job-cv/download', {'id':'one','cv':'Unsaved text'})[0],200)
            render.assert_called_once_with('Unsaved text')
        self.assertEqual(self.request('/api/job-cv?id=one')[1]['cv'], body['cv'])

    def test_job_cv_ai_proposal_uses_posting_and_never_autosaves(self):
        self.seed()
        with server.connect() as con:
            con.execute('INSERT OR REPLACE INTO job_sources VALUES(?,?,?,?,?)',
                        ('source','one','https://example.com',None,json.dumps({'description':'Vue and Nuxt frontend role'})))
        base = (self.root / 'cv.md').read_bytes()
        with patch('cv_review.ask_ai', return_value=json.dumps({'cv':'# Candidate\nReact experience','notes':['Vue experience is undocumented.']})) as ask:
            status, proposal = self.request('/api/job-cv/generate', {'id':'one','cv':'# Candidate\nReact experience','prompt':'Emphasize transferable skills'})
            self.assertEqual(status,200)
            self.assertIn('React',proposal['cv'])
            self.assertEqual(ask.call_args.kwargs['stage'],'drafting')
            self.assertIn('Never turn React/Next',ask.call_args.args[1])
            self.assertIn('Vue and Nuxt',ask.call_args.args[2])
        self.assertFalse(self.request('/api/job-cv?id=one')[1]['saved'])
        self.assertEqual((self.root / 'cv.md').read_bytes(),base)
        with patch('cv_review.ask_ai',return_value='[]'):
            self.assertEqual(self.request('/api/job-cv/generate', {'id':'one','cv':'Valid CV'})[0],400)
        self.assertNotIn('one',server.JOB_CV_BUSY)

    def test_job_cv_missing_description_does_not_call_ai(self):
        self.seed()
        with patch('cv_review.ask_ai') as ask:
            self.assertEqual(self.request('/api/job-cv/generate',{'id':'one','cv':'Valid CV'})[0],400)
            ask.assert_not_called()

    def seed(self):
        with server.connect() as con:
            con.execute('INSERT INTO jobs(id,title,company,location,url,score,status,analysis,found_at) VALUES(?,?,?,?,?,?,?,?,?)',
                        ('one', '<script>test</script>', 'Example', 'Berlin', 'https://example.com', 85, 'shortlisted', '{"summary":"Fits","gaps":[]}', '2026-01-01'))

    def test_existing_data_filters_draft_and_applied_export(self):
        self.seed()
        folder = self.root / 'output' / 'one'
        folder.mkdir()
        (folder / 'application.md').write_text('## Cover letter\nVerified facts only')
        status, result = self.request('/api/jobs?status=shortlisted&q=Example')
        self.assertEqual(status, 200)
        self.assertEqual(result['total'], 1)
        self.assertEqual(self.request('/api/draft?id=one')[1]['text'], '## Cover letter\nVerified facts only')
        self.assertEqual(self.request('/api/applied', {'id': 'one'})[0], 200)
        with server.connect() as con:
            first = dict(con.execute('SELECT * FROM jobs').fetchone())
        self.request('/api/applied', {'id': 'one'})
        with server.connect() as con:
            second = dict(con.execute('SELECT * FROM jobs').fetchone())
        self.assertEqual(first['follow_up_at'], second['follow_up_at'])
        self.assertIn(b'applied', self.request('/api/export')[1])
        self.assertEqual(self.request('/api/stats')[1]['counts']['applied'], 1)

    def test_latex_cv_save_review_and_pdf(self):
        from cv_source import active_markdown

        source = r"""\documentclass{article}
\begin{document}
\textbf{Sample Candidate}
\section{Summary}
Builds web applications.
\section{Experience}
\resumeSubheading{Acme}{2020--2024}{Engineer}{Berlin}
\resumeItem{Built reliable web applications.}
\end{document}"""
        saved = self.request('/api/settings', {'cv': source, 'cv_format': 'tex'})
        self.assertEqual(saved[0], 200)
        settings = self.request('/api/settings')[1]
        self.assertEqual((settings['cv_format'], settings['cv']), ('tex', source))
        markdown = active_markdown(self.root)
        self.assertIn('### Engineer | Acme | Berlin | 2020--2024', markdown)
        self.assertIn('- Built reliable web applications.', markdown)
        with patch('cv_review.ask_ai', side_effect=[
            '{"score":80,"feedback":"Clear experience."}',
            '{"edits":[{"before":"Builds web applications.","after":"Develops web applications.","reason":"Clearer wording."}]}',
        ]):
            request = {'cv': source, 'format': 'tex'}
            self.assertEqual(self.request('/api/cv/review', dict(request, action='score'))[1]['score'], 80)
            self.assertEqual(len(self.request('/api/cv/review', dict(request, action='suggest'))[1]['edits']), 1)
        self.assertEqual(self.request('/api/settings')[1]['cv'], source)
        self.seed()
        folder = self.root / 'output' / 'one'
        folder.mkdir(parents=True, exist_ok=True)
        (folder / 'application.md').write_text('## Tailored summary\nDevelops web applications.\n')
        status, pdf = self.request('/api/cv/pdf', {'id': 'one'})
        self.assertEqual(status, 200)
        self.assertTrue(pdf.startswith(b'%PDF-'))
        self.assertFalse(list(folder.glob('*.pdf')))
        self.assertEqual(self.request('/api/settings', {'cv': 'invalid', 'cv_format': 'tex'})[0], 400)
        self.assertEqual(self.request('/api/settings')[1]['cv'], source)

    def test_settings_and_cv_validation(self):
        self.assertEqual(self.request('/api/settings', {'config': {'min_score': 78}, 'cv': '# My real CV'})[0], 200)
        result = self.request('/api/settings')[1]
        self.assertEqual(result['config']['min_score'], 78)
        self.assertEqual(result['cv'], '# My real CV')
        for changes in ({'min_score': True}, {'min_score': 101}, {'codex_command': '/bin/sh'}, {'boards': {'greenhouse': ['../escape'], 'lever': []}}):
            self.assertEqual(self.request('/api/settings', {'config': changes})[0], 400)
        server.RUN['state'] = 'running'
        self.assertEqual(self.request('/api/settings', {'cv': 'change'})[0], 400)
        server.RUN['state'] = 'idle'

    def test_inbox_and_request_boundaries(self):
        body = dict(title='Python engineer', company='Example', url='https://example.com', description='Python full stack')
        self.assertEqual(self.request('/api/inbox', body)[0], 201)
        self.assertEqual(len(list((self.root / 'inbox').glob('*.txt'))), 1)
        self.assertEqual(self.request('/api/inbox', dict(body, title='Bad|title'))[0], 400)
        self.assertEqual(self.request('/api/inbox', dict(body, url='javascript:alert(1)'))[0], 400)
        self.assertEqual(self.request('/api/inbox', body, {'Origin': 'https://other.example'})[0], 403)
        self.assertEqual(self.request('/api/inbox', body, {'X-Jobpipe': '0'})[0], 403)
        self.assertEqual(self.request('/api/settings', headers={'Host': 'attacker.example'})[0], 403)
        self.assertEqual(self.request('/../../config.json')[0], 404)

    def test_real_pipeline_subprocess_with_fake_codex(self):
        import sys
        fake = self.root / 'fake-codex'
        fake.write_text('#!' + sys.executable + '''
import json,sys
from pathlib import Path
if 'login' in sys.argv: sys.exit(0)
sys.stdin.read()
value = {"score":85,"matches":["Python"],"gaps":[],"german_required":False,"visa_or_relocation_signal":"yes","seniority_fit":"ok","salary_eur_yearly_max":None,"summary":"Good match"}
text = json.dumps(value) if '--output-schema' in sys.argv else '## Cover letter\\nA verified draft.'
Path(sys.argv[sys.argv.index('--output-last-message')+1]).write_text(text)
''')
        fake.chmod(0o755)
        cfg = json.loads((self.root / 'config.json').read_text())
        cfg.update(codex_command=str(fake), use_arbeitnow=False, boards={'greenhouse': [], 'lever': []}, include_keywords=['python'])
        (self.root / 'config.json').write_text(json.dumps(cfg))
        cfg.update(max_llm_jobs_per_run=1, min_relevance=4, location_keywords=['Berlin'], visa_keywords=['visa'])
        (self.root / 'config.json').write_text(json.dumps(cfg))
        self.request('/api/inbox', {'title': 'Engineer', 'description': 'We used Python at an old project.'})
        self.request('/api/inbox', {'title': 'Python engineer in London', 'description': 'Location: London\nPython required'})
        self.request('/api/inbox', {'title': 'Engineer in Berlin', 'description': 'Location: Berlin\nRequirements: Python'})
        self.request('/api/inbox', {'title': 'Python engineer in Berlin', 'description': 'Location: Berlin\nRequirements: Python. Visa support available.'})
        self.assertEqual(self.request('/api/run/start', {})[0], 202)
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            if self.request('/api/run')[1]['state'] not in ('running', 'stopping'): break
            time.sleep(.05)
        result = self.request('/api/run')[1]
        self.assertEqual(result['state'], 'completed', result)
        self.assertEqual(result['counts'], {'found': 4, 'passed': 2, 'sent': 1, 'shortlisted': 1})
        funnel = result['funnel']
        self.assertEqual((funnel['unique_candidates'],funnel['passed'],funnel['selected_for_ai'],funnel['deferred'],funnel['scored'],funnel['failed']), (4,2,1,1,1,0))
        self.assertEqual(sum(funnel['rejected'].values()), 2)
        self.assertTrue((self.root / 'last-search.json').exists())
        jobs = self.request('/api/jobs?status=shortlisted')[1]['jobs']
        self.assertEqual([job['title'] for job in jobs], ['Python engineer in Berlin'])
        self.assertTrue(list((self.root / 'output').glob('*/application.md')))


if __name__ == '__main__':
    unittest.main()
