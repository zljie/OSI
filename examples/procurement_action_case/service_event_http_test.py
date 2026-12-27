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
    def test_missing_authority(self):
        self.assertEqual(self.client.post('/actions/semantic',json=self.body()).status_code,401); self.assertEqual(self.client.post('/events/semantic',json={'event':self.event()},headers=self.buyer).status_code,401); self.assertEqual(self.counts(),(0,0,0))
    def test_wrong_event_source(self):
        e=self.event(); e['source']='local.other'; self.assertEqual(self.client.post('/events/semantic',json={'event':e},headers=self.receiving).status_code,403); self.assertEqual(self.counts(),(0,0,0))

if __name__=='__main__': unittest.main()
