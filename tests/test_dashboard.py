import io
import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from bot import PrintBot
from dashboard_service import (AppError, COOKIE, attach_file, authenticate, dashboard_state,
                               dashboard_ticket, password_hash, prepare_file, read_claims,
                               session, sign_claims, update_ticket)
from storage import Store
from api import dashboard


class FakeAPI:
    def __init__(self):
        self.calls=[]

    def call(self, method, payload):
        self.calls.append((method,payload))
        return {'message_id':1}


class DashboardTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.hash=password_hash('a-test-password-1234')

    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.store=Store(Path(self.tmp.name)/'test.db')
        self.store.initialize=lambda:None
        self.api=FakeAPI()
        self.bot=PrintBot(self.api,self.store,2002)
        self.env=mock.patch.dict(os.environ,{'DASHBOARD_SESSION_SECRET':'s'*48,'DASHBOARD_PASSWORD_HASH':self.hash,
                                            'PRINTER_USER_ID':'2002','BOT_TOKEN':'test-token','DATABASE_URL':'test'})
        self.env.start()
        self.data={'file_id':'file-1','file_name':'poster.pdf','file_size':100,'size':'18 x 24 in',
                   'paper':'Normal paper material','copies':2,'due_date':'2026-01-01',
                   'destination':'Front desk','purpose':'An event',
                   'files':[{'file_id':'file-1','file_name':'poster.pdf','file_size':100},
                            {'file_id':'file-2','file_name':'large.png','file_size':100_000_000}]}
        self.id=self.store.create_ticket(1001,'Design team',self.data)

    def tearDown(self):
        self.env.stop();self.store.close();self.tmp.cleanup()

    def ticket(self):
        return dashboard_ticket(self.store,self.store.dashboard_ticket(self.id),history=True)

    def invoke(self, method='GET', body=None, cookie='', origin='https://example.com'):
        endpoint=dashboard.handler.__new__(dashboard.handler)
        raw=json.dumps(body).encode() if body else b''
        endpoint.command=method;endpoint.path='/api/dashboard'
        endpoint.headers={'Host':'example.com','Origin':origin,'Cookie':cookie,
                          'Content-Type':'application/json','Content-Length':str(len(raw)),'X-Forwarded-For':'127.0.0.1'}
        endpoint.rfile=io.BytesIO(raw);endpoint.wfile=io.BytesIO();statuses=[];headers={}
        endpoint.send_response=statuses.append
        endpoint.send_header=lambda key,value:headers.update({key:value})
        endpoint.end_headers=lambda:None
        with mock.patch.object(dashboard,'PostgresStore',lambda _:self.store),mock.patch.object(self.store,'close',lambda:None):
            endpoint.run_action()
        return statuses[0],json.loads(endpoint.wfile.getvalue()),headers

    def test_authentication_origin_password_changes_and_no_public_tickets(self):
        status,data,_=self.invoke()
        self.assertEqual(status,401);self.assertNotIn('tickets',data)
        status,_,_=self.invoke('POST',{'kind':'login','password':'a-test-password-1234'},origin='https://evil.example')
        self.assertEqual(status,403)
        self.assertEqual(self.invoke('POST',{'kind':'login','password':'wrong'})[0],401)
        status,_,headers=self.invoke('POST',{'kind':'login','password':'a-test-password-1234'})
        self.assertEqual(status,200)
        cookie=headers['Set-Cookie'].split(';')[0]
        self.assertIn('HttpOnly',headers['Set-Cookie']);self.assertIn('Secure',headers['Set-Cookie'])
        self.assertEqual(self.invoke(cookie=cookie)[0],200)
        status,_,_=self.invoke('POST',{'kind':'password','current_password':'a-test-password-1234','new_password':'a-different-password-4567'},cookie)
        self.assertEqual(status,200)
        self.assertEqual(self.invoke(cookie=cookie)[0],401)
        expired=sign_claims({'purpose':'session','exp':int(time.time())-1,'password':'irrelevant'})
        with self.assertRaises(AppError):authenticate(self.store,f'{COOKIE}={expired}')
        valid=session(self.store)
        with self.assertRaises(AppError):authenticate(self.store,f'{COOKIE}={valid[:-1]}x')

    def test_all_statuses_and_pagination_include_every_ticket(self):
        for _ in range(205):self.store.create_ticket(1001,None,self.data)
        self.store.transition(self.id,2002,'pending','collected')
        first=dashboard_state(self.store)
        second=dashboard_state(self.store,first['next'])
        self.assertEqual(len(first['tickets'])+len(second['tickets']),206)
        self.assertIsNone(second['next'])
        self.assertEqual(first['tickets'][0]['status'],'collected')
        self.assertNotIn('file_id',json.dumps(first))
        self.assertEqual(len(first['tickets'][0]['files']),2)

    def test_edit_overdue_request_hold_schedule_and_preserve_originals(self):
        old=self.ticket()
        payload={'ticket_id':self.id,'version':old['version'],'fields':{'copies':'3','paper':'Glossy Photo Paper',
                 'plan_status':'hold','priority':'urgent','printer_type':'Roll printer','staff_notes':'Waiting for stock',
                 'scheduled_date':'2026-10-30'}}
        updated=update_ticket(self.bot,self.store,2002,payload)['ticket']
        self.assertEqual(updated['copies'],3);self.assertEqual(updated['due_date'],'2026-01-01')
        self.assertEqual(updated['plan_status'],'hold');self.assertEqual(len(updated['files']),2)
        self.assertEqual(self.store.get_ticket(self.id)['file_id'],'file-1')
        self.assertEqual(len(self.api.calls),0)
        with self.assertRaisesRegex(AppError,'changed elsewhere'):update_ticket(self.bot,self.store,2002,payload)
        for fields in ({'size':'30 x 40 in'},{'copies':'0'},{'status':'returned','return_reason':''},{'plan_status':'scheduled','scheduled_date':''}):
            with self.assertRaises(AppError):update_ticket(self.bot,self.store,2002,{'ticket_id':self.id,'version':updated['version'],'fields':fields})

    def test_status_notifications_and_bot_change_conflict(self):
        ticket=self.ticket()
        approved=update_ticket(self.bot,self.store,2002,{'ticket_id':self.id,'version':ticket['version'],
            'fields':{'status':'approved','estimated_completion':'Friday'}})['ticket']
        self.assertEqual(approved['status'],'approved')
        self.assertTrue(any(method=='sendMessage' and payload['chat_id']==1001 for method,payload in self.api.calls))
        self.store.transition(self.id,2002,'approved','ready',field='pickup_details',detail='Front desk')
        with self.assertRaisesRegex(AppError,'changed elsewhere'):
            update_ticket(self.bot,self.store,2002,{'ticket_id':self.id,'version':approved['version'],'fields':{'copies':'5'}})

    def test_private_file_grants_large_files_and_replacement_checks(self):
        grant=prepare_file(self.store,{'ticket_id':self.id,'index':0})['grant']
        claims=read_claims(grant,'file')
        self.assertEqual(claims['file_id'],'file-1')
        with self.assertRaises(AppError):prepare_file(self.store,{'ticket_id':self.id,'index':2})
        with self.assertRaisesRegex(AppError,'20 MB'):prepare_file(self.store,{'ticket_id':self.id,'index':1})
        large=read_claims(prepare_file(self.store,{'ticket_id':self.id,'index':1,'operation':'upload'})['grant'],'file')
        receipt=sign_claims({**large,'purpose':'receipt'})
        attach_file(self.store,2002,receipt)
        self.assertTrue(self.ticket()['files'][1]['browser_copy'])
        cached=read_claims(prepare_file(self.store,{'ticket_id':self.id,'index':1})['grant'],'file')
        self.assertTrue(cached['cached'])
        self.store.db.execute("UPDATE tickets SET file_id='new',files='[]' WHERE id=?",(self.id,));self.store.db.commit()
        with self.assertRaisesRegex(AppError,'artwork changed'):attach_file(self.store,2002,receipt)

    def test_sign_in_attempts_are_limited(self):
        for _ in range(10):self.assertTrue(self.store.dashboard_login_attempt('test',100))
        self.assertFalse(self.store.dashboard_login_attempt('test',100))
        self.assertTrue(self.store.dashboard_login_attempt('test',1001))

    def test_legacy_size_can_be_preserved_while_planning(self):
        self.store.db.execute("UPDATE tickets SET size='A3' WHERE id=?",(self.id,));self.store.db.commit()
        ticket=self.ticket()
        result=update_ticket(self.bot,self.store,2002,{'ticket_id':self.id,'version':ticket['version'],
            'fields':{'plan_status':'hold','staff_notes':'Review this older request'}})['ticket']
        self.assertEqual(result['size'],'A3')
        self.assertEqual(result['plan_status'],'hold')


if __name__=='__main__':unittest.main()
