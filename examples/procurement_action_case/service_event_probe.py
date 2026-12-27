# Licensed to the Apache Software Foundation (ASF) under one
# or more contributor license agreements. See the NOTICE file
# distributed with this work for additional information
# regarding copyright ownership. The ASF licenses this file
# to you under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
# http://www.apache.org/licenses/LICENSE-2.0
# Unless required by applicable law or agreed to in writing,
# software distributed under the License is distributed on an
# "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND.
"""Local candidate, not an OSSIE schema or production service/broker.
Reuse pinned sample_lines and the two host parameter mappings; preserve quantities.
Run: python service_event_probe.py -v (stdlib only).
"""
import hashlib
import json
import sqlite3
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from decimal import Decimal

BASE = Path(__file__).parent / 'fixtures' / 'sample_lines.json'
ACTION = 'RequestOverReceiptReview'
HOSTS = {'semantic': 'line_id', 'ontology': 'order_line'}
DEFINITION = 'local-service-event-v1'

class Rejected(Exception):
    pass

class Service:
    def __init__(self, db):
        self.db = sqlite3.connect(db, timeout=5, isolation_level=None)
        self.db.executescript('''CREATE TABLE IF NOT EXISTS reviews(line TEXT PRIMARY KEY, id TEXT UNIQUE, actor TEXT, reason TEXT, state TEXT);
        CREATE TABLE IF NOT EXISTS calls(actor TEXT, host TEXT, key TEXT, fingerprint TEXT, line TEXT, id TEXT, metadata TEXT, PRIMARY KEY(actor,host,key));
        CREATE TABLE IF NOT EXISTS outbox(id TEXT PRIMARY KEY, payload TEXT, sent INTEGER DEFAULT 0);''')
        self.lines = json.loads(BASE.read_text())
        self.scope = {'buyer': {'V01','V02'}}  # trusted local policy, not an authentication API

    def close(self):
        self.db.close()

    def authorize(self, actor, line, revision):
        rows = [r for r in self.lines if r['line_id'] == line]
        if len(rows) != 1: raise Rejected('TARGET_NOT_UNIQUE')
        r = rows[0]
        if r['supplier_code'] not in self.scope.get(actor, set()): raise Rejected('FORBIDDEN')
        if type(revision) is not int or revision != r['revision']: raise Rejected('STALE_REVISION')
        return r

    def call(self, host, params, actor, key, revision, definition=DEFINITION, mode='sync', correlation=None, causation=None, event_fingerprint=None):
        if host not in HOSTS or set(params) != {HOSTS[host], 'reason'}: raise Rejected('PARAMETER_SHAPE')
        line, reason = params[HOSTS[host]], params['reason']
        if not all(isinstance(x,str) and x.strip() for x in (line,reason,key)): raise Rejected('INVALID_INPUT')
        if definition != DEFINITION: raise Rejected('DEFINITION_CONFLICT')
        if mode not in ('sync','accepted','unknown'): raise Rejected('INVALID_MODE')
        r = self.authorize(actor,line,revision)
        meta = dict(revision=revision, definition=definition, correlation=correlation or key, causation=causation or key, event_fingerprint=event_fingerprint, action=ACTION, host=host, actor=actor)
        fp = hashlib.sha256(json.dumps([line,reason,meta],sort_keys=True).encode()).hexdigest()
        self.db.execute('BEGIN IMMEDIATE')
        try:
            old = self.db.execute('SELECT fingerprint,id FROM calls WHERE actor=? AND host=? AND key=?',(actor,host,key)).fetchone()
            if old:
                if old[0] != fp: raise Rejected('IDEMPOTENCY_CONFLICT')
                rid = old[1]
            else:
                if r['status'] != 'confirmed' or Decimal(r['accepted_qty']) <= Decimal('1.05')*Decimal(r['ordered_qty']): raise Rejected('RULE_FALSE')
                if self.db.execute('SELECT 1 FROM reviews WHERE line=?',(line,)).fetchone(): raise Rejected('OPEN_REVIEW_EXISTS')
                rid = 'REV-'+hashlib.sha256(line.encode()).hexdigest()[:16]
                self.db.execute('INSERT INTO reviews VALUES(?,?,?,?,?)',(line,rid,actor,reason,'pending'))
                self.db.execute('INSERT INTO calls VALUES(?,?,?,?,?,?,?)',(actor,host,key,fp,line,rid,json.dumps(meta,sort_keys=True)))
            self.db.execute('COMMIT')
        except BaseException:
            self.db.execute('ROLLBACK'); raise
        if mode != 'sync': return {'status':mode,'key':key}  # no success publication yet
        return self.confirm(host,actor,key,revision)

    def confirm(self,host,actor,key,revision):
        self.db.execute('BEGIN IMMEDIATE')
        try:
            row=self.db.execute('SELECT line,id,metadata FROM calls WHERE actor=? AND host=? AND key=?',(actor,host,key)).fetchone()
            if not row: raise Rejected('OUTCOME_UNKNOWN')
            line,rid,meta=row
            meta=json.loads(meta)
            if meta['revision']!=revision: raise Rejected('OUTCOME_REVISION_MISMATCH')
            self.authorize(actor,line,revision)
            state=self.db.execute('SELECT state FROM reviews WHERE line=? AND id=?',(line,rid)).fetchone()
            if state != ('pending',): raise Rejected('READBACK_NOT_CONFIRMED')
            payload=dict(type='OverReceiptReviewRequested',version=1,source='local.procurement',id=rid,subject=line,object_revision=revision,request_id=rid,status='pending',correlation=meta['correlation'],causation=meta['causation'],time=datetime.now(timezone.utc).isoformat(),definition=meta['definition'])
            self.db.execute('INSERT OR IGNORE INTO outbox(id,payload) VALUES(?,?)',(rid,json.dumps(payload,sort_keys=True)))
            self.db.execute('COMMIT')
        except BaseException:
            self.db.execute('ROLLBACK'); raise
        return {'status':'completed','request_id':rid,'review_status':'pending','line':line}

    def consume(self,host,event,actor,authenticated_source,mode='sync'):
        required={'type','version','source','id','subject','object_revision','time','reason','correlation','causation'}
        if host not in HOSTS: raise Rejected('PARAMETER_SHAPE')
        if set(event)!=required or event['type']!='OverReceiptDetected' or type(event['version']) is not int or event['version']!=1: raise Rejected('EVENT_CONTRACT')
        if authenticated_source!='local.receiving' or event['source']!=authenticated_source: raise Rejected('EVENT_SOURCE')
        if not all(isinstance(event[k],str) and event[k].strip() for k in ('id','subject','correlation','causation','time','reason')): raise Rejected('EVENT_CONTRACT')
        try:
            if datetime.fromisoformat(event['time']).utcoffset() is None: raise ValueError()
        except ValueError: raise Rejected('EVENT_TIME')
        if event['id']==event['causation']: raise Rejected('EVENT_LOOP')
        key='event:'+event['source']+':'+event['id']
        return self.call(host,{HOSTS[host]:event['subject'],'reason':event['reason']},actor,key,event['object_revision'],mode=mode,correlation=event['correlation'],causation=event['id'],event_fingerprint=hashlib.sha256(json.dumps(event,sort_keys=True).encode()).hexdigest())

    def publish(self,send):
        # At-least-once: a crash after send but before marking can redeliver same ID.
        for rid,payload in self.db.execute('SELECT id,payload FROM outbox WHERE sent=0').fetchall():
            send(json.loads(payload))
            self.db.execute('UPDATE outbox SET sent=1 WHERE id=?',(rid,))

class Tests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(); self.path=Path(self.tmp.name)/'test.db'; self.s=Service(self.path)
    def tearDown(self):
        self.s.close(); self.tmp.cleanup()
    def counts(self):
        return tuple(self.s.db.execute('SELECT count(*) FROM '+t).fetchone()[0] for t in ('reviews','calls','outbox'))
    def invoke(self,host='semantic',line='B',key='k',mode='sync',revision=1,actor='buyer',definition=DEFINITION):
        return self.s.call(host,{HOSTS[host]:line,'reason':'review'},actor,key,revision,definition,mode)
    def event(self,**kw):
        return dict(dict(type='OverReceiptDetected',version=1,source='local.receiving',id='e1',subject='B',object_revision=1,time='2026-12-27T12:00:00+08:00',reason='review',correlation='c1',causation='receipt1'),**kw)
    def consume(self,host='ontology',actor='buyer',source='local.receiving',mode='sync',**kw):
        return self.s.consume(host,self.event(**kw),actor,source,mode)
    def test_semantic_direct(self):
        self.assertEqual(self.invoke()['review_status'],'pending'); self.assertEqual(self.counts(),(1,1,1)); self.assertEqual((self.s.lines[1]['ordered_qty'],self.s.lines[1]['accepted_qty']),(50,55))
    def test_ontology_direct(self):
        self.assertEqual(self.invoke('ontology')['status'],'completed'); self.assertEqual(self.counts(),(1,1,1))
    def test_rule_threshold(self):
        for line in ('A','C','D','F'):
            with self.assertRaisesRegex(Rejected,'RULE_FALSE'): self.invoke(line=line)
        self.assertEqual(self.counts(),(0,0,0))
    def test_event_duplicate(self):
        self.assertEqual(self.consume(),self.consume()); self.assertEqual(self.counts(),(1,1,1))
    def test_event_direct_no_double_write(self):
        self.invoke()
        with self.assertRaisesRegex(Rejected,'OPEN_REVIEW_EXISTS'): self.consume()
        self.assertEqual(self.counts(),(1,1,1))
    def test_async_accepted_then_confirm(self):
        self.assertEqual(self.invoke(mode='accepted')['status'],'accepted'); self.assertEqual(self.counts(),(1,1,0)); self.s.confirm('semantic','buyer','k',1); self.assertEqual(self.counts(),(1,1,1))
    def test_unknown_restart_confirm(self):
        self.assertEqual(self.invoke(mode='unknown')['status'],'unknown'); self.assertEqual(self.counts(),(1,1,0)); self.s.close(); self.s=Service(self.path); self.s.confirm('semantic','buyer','k',1); self.assertEqual(self.counts(),(1,1,1))
    def test_publish_failure_recovery(self):
        self.consume(); seen=[]
        def lost(e):
            seen.append(e); raise IOError('ack lost')
        with self.assertRaises(IOError): self.s.publish(lost)
        self.s.close(); self.s=Service(self.path); self.s.publish(seen.append); self.assertEqual(seen[0],seen[1]); self.assertEqual(seen[1]['type'],'OverReceiptReviewRequested'); self.assertEqual(seen[1]['causation'],'e1'); self.assertEqual(self.counts(),(1,1,1)); self.s.publish(seen.append); self.assertEqual(len(seen),2)
    def test_event_auth_and_version(self):
        for kwargs,reason in [({'source':'evil'},'EVENT_SOURCE'),({'version':2},'EVENT_CONTRACT'),({'object_revision':0},'STALE_REVISION'),({'actor':'other'},'FORBIDDEN'),({'time':'2026-12-27'},'EVENT_TIME'),({'causation':'e1'},'EVENT_LOOP'),({'type':'OverReceiptReviewRequested'},'EVENT_CONTRACT')]:
            with self.assertRaisesRegex(Rejected,reason): self.consume(**kwargs)
        self.assertEqual(self.counts(),(0,0,0))
    def test_revoked_replay(self):
        self.consume(); self.s.scope.clear()
        with self.assertRaisesRegex(Rejected,'FORBIDDEN'): self.consume()
        self.assertEqual(self.counts(),(1,1,1))
    def test_event_payload_conflict(self):
        self.consume()
        with self.assertRaisesRegex(Rejected,'IDEMPOTENCY_CONFLICT'): self.consume(reason='changed')
        self.assertEqual(self.counts(),(1,1,1))
    def test_definition_conflict(self):
        self.invoke()
        with self.assertRaisesRegex(Rejected,'DEFINITION_CONFLICT'): self.invoke(definition='other')
        self.assertEqual(self.counts(),(1,1,1))
    def test_event_changed_time_rejected(self):
        self.consume()
        with self.assertRaisesRegex(Rejected,'IDEMPOTENCY_CONFLICT'): self.consume(time='2026-12-27T12:01:00+08:00')
        self.assertEqual(self.counts(),(1,1,1))
    def test_async_event_metadata_survives_restart(self):
        self.consume(mode='unknown'); self.assertEqual(self.counts(),(1,1,0))
        self.s.close(); self.s=Service(self.path)
        self.s.confirm('ontology','buyer','event:local.receiving:e1',1)
        seen=[]; self.s.publish(seen.append)
        self.assertEqual((seen[0]['correlation'],seen[0]['causation']),('c1','e1'))
        self.assertIsNotNone(datetime.fromisoformat(seen[0]['time']).utcoffset())
    def test_unknown_missing_no_event(self):
        with self.assertRaisesRegex(Rejected,'OUTCOME_UNKNOWN'): self.s.confirm('semantic','buyer','missing',1)
        self.assertEqual(self.counts(),(0,0,0))

if __name__=='__main__': unittest.main()
