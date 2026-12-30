# Licensed to the Apache Software Foundation (ASF) under one
# or more contributor license agreements. See the NOTICE file
# distributed with this work for additional information
# regarding copyright ownership. The ASF licenses this file
# to you under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
# http://www.apache.org/licenses/LICENSE-2.0
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
"""Loopback-only ASGI contract tests. No real authentication or external broker."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from fastapi import FastAPI, Header, HTTPException
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from service_event_probe import Service, Rejected, HOSTS, DEFINITION


def build_app(path):
    app=FastAPI()
    def execute(work):
        s=Service(path)
        try:
            result=work(s)
            return JSONResponse(result,status_code=202 if result['status'] in ('accepted','unknown') else 200)
        except Rejected as e:
            raise HTTPException(403 if str(e) in ('FORBIDDEN','EVENT_SOURCE') else 409,detail=str(e))
        finally:
            s.close()
    def authorize(token, expected):
        if token!=expected: raise HTTPException(401,'TEST_AUTH_REQUIRED')
    @app.post('/actions/{host}')
    def call(host:str, body:dict, authorization:str=Header(default='')):
        authorize(authorization,'Bearer test-buyer')
        return execute(lambda s:s.call(host,body['parameters'],'buyer',body['key'],body['revision'],body['definition'],body.get('mode','sync')))
    @app.post('/events/{host}')
    def event(host:str, body:dict, authorization:str=Header(default='')):
        authorize(authorization,'Bearer test-receiving')
        return execute(lambda s:s.consume(host,body['event'],'buyer','local.receiving',body.get('mode','sync')))
    @app.post('/outcomes/{host}')
    def confirm(host:str, body:dict, authorization:str=Header(default='')):
        authorize(authorization,'Bearer test-buyer')
        return execute(lambda s:s.confirm(host,'buyer',body['key'],body['revision']))
    return app


class HTTPTests(unittest.TestCase):
    def setUp(self):
        self.tmp=TemporaryDirectory(); self.path=Path(self.tmp.name)/'service.db'; self.client=TestClient(build_app(self.path))
        self.buyer={'Authorization':'Bearer test-buyer'}; self.receiving={'Authorization':'Bearer test-receiving'}
    def tearDown(self): self.client.close(); self.tmp.cleanup()
    def body(self,host='semantic',mode='sync'):
        return dict(parameters={HOSTS[host]:'B','reason':'review'},key='k',revision=1,definition=DEFINITION,mode=mode)
    def event(self):
        return dict(type='OverReceiptDetected',version=1,source='local.receiving',id='event-http',subject='B',object_revision=1,time='2026-12-27T12:00:00+08:00',reason='review',correlation='corr',causation='receipt')
    def counts(self):
        s=Service(self.path)
        try: return tuple(s.db.execute('SELECT count(*) FROM '+t).fetchone()[0] for t in ('reviews','calls','outbox'))
        finally: s.close()
    def test_service_sync_semantic(self):
        r=self.client.post('/actions/semantic',json=self.body(),headers=self.buyer); self.assertEqual(r.status_code,200); self.assertEqual(r.json()['review_status'],'pending'); self.assertEqual(self.counts(),(1,1,1))
    def test_service_unknown_ontology(self):
        r=self.client.post('/actions/ontology',json=self.body('ontology','unknown'),headers=self.buyer); self.assertEqual(r.status_code,202); self.assertEqual(self.counts(),(1,1,0)); r=self.client.post('/outcomes/ontology',json={'key':'k','revision':1},headers=self.buyer); self.assertEqual(r.status_code,200); self.assertEqual(self.counts(),(1,1,1))
    def test_event_duplicate_over_http(self):
        b={'event':self.event()}; a=self.client.post('/events/ontology',json=b,headers=self.receiving); c=self.client.post('/events/ontology',json=b,headers=self.receiving); self.assertEqual(a.status_code,200); self.assertEqual(a.json(),c.json()); self.assertEqual(self.counts(),(1,1,1))

    def assert_event_replay(self, first, second):
        body = {'event': self.event()}
        original = self.client.post(f'/events/{first}', json=body, headers=self.receiving)
        replay = self.client.post(f'/events/{second}', json=body, headers=self.receiving)
        self.assertEqual((original.status_code, replay.status_code), (200, 200))
        self.assertEqual(original.json()['review_status'], 'pending')
        self.assertEqual(replay.json(), original.json())
        changed = {'event': {**self.event(), 'reason': 'changed'}}
        conflict = self.client.post(f'/events/{second}', json=changed, headers=self.receiving)
        self.assertEqual((conflict.status_code, conflict.json()['detail']), (409, 'IDEMPOTENCY_CONFLICT'))
        self.assertEqual(self.counts(), (1, 1, 1))

    def test_semantic_then_ontology_event(self):
        self.assert_event_replay('semantic', 'ontology')

    def test_ontology_then_semantic_event(self):
        self.assert_event_replay('ontology', 'semantic')

    def test_async_replay_points_to_original_outcome(self):
        for host, mode in (('ontology', 'accepted'), ('semantic', 'unknown')):
            body = {'event': self.event(), 'mode': mode}
            response = self.client.post(f'/events/{host}', json=body, headers=self.receiving)
            self.assertEqual(response.status_code, 202)
            self.assertEqual(response.json(), {'status': mode, 'key': 'event:local.receiving:event-http',
                                               'origin_host': 'ontology'})
        query = {'key': response.json()['key'], 'revision': 1}
        wrong = self.client.post('/outcomes/semantic', json=query, headers=self.buyer)
        self.assertEqual((wrong.status_code, wrong.json()['detail']), (409, 'OUTCOME_UNKNOWN'))
        self.assertEqual(self.counts(), (1, 1, 0))
        confirmed = self.client.post('/outcomes/ontology', json=query, headers=self.buyer)
        self.assertEqual(confirmed.status_code, 200)
        self.assertEqual(confirmed.json()['review_status'], 'pending')
        self.assertEqual(self.counts(), (1, 1, 1))

    def test_direct_calls_and_outcomes_stay_host_scoped(self):
        for host, status in (('semantic', 200), ('ontology', 409)):
            result = self.client.post(f'/actions/{host}', json=self.body(host), headers=self.buyer)
            self.assertEqual(result.status_code, status)
        self.assertEqual(result.json()['detail'], 'OPEN_REVIEW_EXISTS')
        wrong = self.client.post('/outcomes/ontology', json={'key': 'k', 'revision': 1}, headers=self.buyer)
        self.assertEqual((wrong.status_code, wrong.json()['detail']), (409, 'OUTCOME_UNKNOWN'))
        self.assertEqual(self.counts(), (1, 1, 1))

    def test_missing_authority(self):
        self.assertEqual(self.client.post('/actions/semantic',json=self.body()).status_code,401); self.assertEqual(self.client.post('/events/semantic',json={'event':self.event()},headers=self.buyer).status_code,401); self.assertEqual(self.counts(),(0,0,0))
    def test_wrong_event_source(self):
        e=self.event(); e['source']='local.other'; self.assertEqual(self.client.post('/events/semantic',json={'event':e},headers=self.receiving).status_code,403); self.assertEqual(self.counts(),(0,0,0))

if __name__=='__main__': unittest.main()
