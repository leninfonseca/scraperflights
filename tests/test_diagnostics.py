"""Deterministic probes for common failures and ambiguous or hostile inputs."""
from datetime import date,datetime,timedelta,timezone
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
from io import BytesIO
from zipfile import ZipFile
import json
import random
import sqlite3
from scraperflights.core import Search,Offer,eligible,rank,now,money
from scraperflights.analysis.metrics import normalize,analyze
from scraperflights.analysis.imports import read_tables,report_rows,table_rows
from scraperflights.analysis.service import history
from scraperflights.connectors.web.agency import TripComWeb,WegoWeb
from scraperflights.http import Client
from scraperflights.cli import run_search, providers_for


def analysis_row(**changes):
    return dict(amount='100',observed_at='2026-12-01T10:00:00Z',origin='BCN',destination='MTY',
                departure='2027-01-15',currency='EUR',transport_mode='flight',scope='user_reference')|changes


def workbook(kind,value):
    buffer=BytesIO()
    with ZipFile(buffer,'w') as archive:
        archive.writestr('xl/workbook.xml','<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheets><sheet name="Data" r:id="r1"/></sheets></workbook>')
        archive.writestr('xl/_rels/workbook.xml.rels','<Relationships><Relationship Id="r1" Target="worksheets/sheet.xml"/></Relationships>')
        archive.writestr('xl/sharedStrings.xml','<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><si><t>999</t></si></sst>')
        archive.writestr('xl/worksheets/sheet.xml',f'<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData><row><c r="A1" t="inlineStr"><is><t>direct</t></is></c></row><row><c r="A2" t="{kind}"><v>{value}</v></c></row></sheetData></worksheet>')
    return buffer.getvalue()


class DiagnosticCases(TestCase):
    def setUp(self):
        self.day=(date.today()+timedelta(days=40)).isoformat()
        self.search=Search('BCN','MAD',self.day)
        self.sellers={'Example':{'status':'approved','reviewed_at':date.today().isoformat(),'evidence_url':'https://example.test/review'}}

    def test_strict_search_types_and_canonical_dates(self):
        for changes in [{'adults':True},{'adults':1.5},{'cabin_bags':False},{'checked_bags':-1},{'checked_bags':10},
                        {'origin':[]},{'destination':{}},{'direct':'false'},{'return_date':False},{'departure':self.day.replace('-','')}]:
            with self.subTest(changes=changes),self.assertRaises(ValueError):
                Search(**(vars(self.search)|changes))

    def test_future_naive_and_bad_revalidation_never_win(self):
        future=(datetime.now(timezone.utc)+timedelta(days=1)).isoformat()
        for stamp in [future,'2026-12-01T10:00:00','not-a-time',None,[]]:
            offer=Offer('test','same','Example',[],'20','EUR',total='20',verified_at=stamp)
            self.assertIn('not_freshly_revalidated',eligible(offer,self.search,self.sellers))
        self.assertNotIn('not_freshly_revalidated',eligible(Offer('test','same','Example',[],'20','EUR',total='20',verified_at=now()),self.search,self.sellers))

    def test_duplicate_order_cannot_choose_stale_price(self):
        current=datetime.now(timezone.utc)
        old=Offer('test','same','Example',[],'10','EUR',total='10',observed_at=(current-timedelta(seconds=10)).isoformat(),verified_at=current.isoformat())
        new=Offer('test','same','Example',[],'25','EUR',total='25',observed_at=current.isoformat(),verified_at=current.isoformat())
        for offers in [[old,new],[new,old]]:
            accepted,pending=rank(offers,self.search,self.sellers)
            self.assertEqual([row['amount'] for row in accepted],['25']);self.assertFalse(pending)

    def test_duplicate_same_time_conflict_has_no_winner(self):
        stamp=now()
        a=Offer('test','same','Example',[],'10','EUR',total='10',observed_at=stamp,verified_at=stamp)
        b=Offer('test','same','Example',[],'20','EUR',total='20',observed_at=stamp,verified_at=stamp)
        accepted,pending=rank([a,b],self.search,self.sellers)
        self.assertFalse(accepted);self.assertEqual(len(pending),2)
        self.assertTrue(all('conflicting_duplicate_reference' in row['exclusion_reasons'] for row in pending))
        self.assertEqual(a.warnings,[])

    def test_duplicate_identity_does_not_merge_currencies(self):
        a=Offer('test','same','Example',[],'10','EUR',total='10',verified_at=now())
        b=Offer('test','same','Example',[],'200','MXN',total='200',verified_at=now())
        accepted,pending=rank([a,b],self.search,self.sellers)
        self.assertEqual(len(accepted),1);self.assertEqual(len(pending),1)

    def test_extreme_numeric_values_rejected_before_statistics(self):
        for price in ['9e999999','1e1000000','Infinity','NaN','9'*200]:
            with self.subTest(price=price):
                accepted,rejected=normalize([analysis_row(amount=price)])
                self.assertFalse(accepted);self.assertEqual(len(rejected),1)
                with self.assertRaises(ValueError):money(price)
        with self.assertRaises(ValueError):money('oops')

    def test_malformed_reports_and_deep_comparisons_validate(self):
        for value in [{'pairs':[None]},{'pairs':{}},{'pairs':[{'runs':[]}]},
                      {'search':[],'sources':[],'observations':[]}, {'search':{},'sources':[],'observations':[None]}]:
            with self.subTest(value=value),self.assertRaises(ValueError):report_rows(value)
        value={'search':{},'sources':[],'observations':[]}
        for _ in range(12):value={'pairs':[{'runs':{'a':value}}]}
        with self.assertRaises(ValueError):report_rows(value)

    def test_history_continues_after_corrupt_file_and_sqlite_row(self):
        good={'search':{},'sources':[],'observations':[analysis_row()]}
        bad={'pairs':[None]}
        with TemporaryDirectory() as folder:
            root=Path(folder);db=root/'history.sqlite'
            with sqlite3.connect(db) as connection:
                connection.execute('CREATE TABLE runs (payload TEXT)')
                connection.execute('INSERT INTO runs VALUES (?)',(json.dumps(good),))
                connection.execute('INSERT INTO runs VALUES (?)',(json.dumps(bad),))
            (root/'bad.json').write_text(json.dumps(bad))
            (root/'good.json').write_text(json.dumps(good))
            result=history(root,db)
            self.assertEqual(len(result['records']),2)
            self.assertEqual(len(result['issues']),2)

    def test_oversized_csv_and_invalid_xlsx_are_controlled_errors(self):
        with self.assertRaises(ValueError):read_tables('data.csv',('amount\n'+'x'*200000).encode())
        for index in ['-1','1','invalid']:
            with self.subTest(index=index),self.assertRaises(ValueError):read_tables('data.xlsx',workbook('s',index))
        self.assertIs(read_tables('data.xlsx',workbook('b','1'))[0]['rows'][0]['direct'],True)
        with self.assertRaises(ValueError):table_rows([['amount'],['25',0]])

    def test_zero_departure_without_excel_epoch_is_not_empty_date(self):
        accepted,rejected=normalize([analysis_row(departure=0)])
        self.assertFalse(accepted);self.assertEqual(len(rejected),1)

    def test_deterministic_input_mutations_do_not_raise(self):
        rng=random.Random(741)
        values=[None,True,False,[],{},'',0,-1,'bad','1e999999',1.25]
        fields=list(analysis_row())
        for _ in range(500):
            row=analysis_row(**{rng.choice(fields):rng.choice(values)})
            accepted,rejected=normalize([row])
            self.assertEqual(len(accepted)+len(rejected),1)
            if accepted:analyze(accepted)

    def test_tripcom_shared_url_different_flights_is_ambiguous(self):
        search=self.search
        url=f'https://es.trip.com/flights/test?flighttype=s&ddate={search.departure}'
        flight={'@type':'Flight','departureAirport':{'iataCode':'BCN'},'arrivalAirport':{'iataCode':'MAD'},
                'departureTime':search.departure+'T10:00:00+01:00','flightNumber':'IB1','isNonstop':True,
                'offers':{'price':30,'priceCurrency':'EUR','url':url}}
        html='<script type="application/ld+json">'+json.dumps([flight,flight|{'flightNumber':'IB2'}])+'</script>'
        self.assertEqual(TripComWeb(Client()).extract(html,search),[])

    def test_wego_non_list_hydration_chunk_does_not_crash(self):
        html='<script>self.__next_f.push(null);self.__next_f.push(1);</script>'
        self.assertIsNone(WegoWeb(Client()).extract(html,self.search))

    def test_empty_provider_set_is_not_complete_coverage(self):
        search=Search('BCN','MTY',self.day,direct=False)
        providers=providers_for(search,['train'])
        self.assertEqual(providers,[])
        result=run_search(search,providers,{})
        self.assertFalse(result['coverage_complete'])
        self.assertEqual(result['http_requests'],0)


class HttpDiagnosticCases(TestCase):
    def server(self,folder):
        from contextlib import contextmanager
        from functools import partial
        from http.server import ThreadingHTTPServer
        from threading import Lock,Thread
        from scraperflights.viewer import DashboardHandler
        class QuietHandler(DashboardHandler):
            request_timeout=0.15
            def log_message(self,*args):pass
        @contextmanager
        def running():
            lock=Lock()
            handler=partial(QuietHandler,directory=Path(folder),database=Path(folder)/'db.sqlite',search_lock=lock)
            with ThreadingHTTPServer(('127.0.0.1',0),handler) as server:
                thread=Thread(target=server.serve_forever,daemon=True);thread.start()
                try:yield server.server_port,lock
                finally:server.shutdown();thread.join()
        return running()

    def post(self,port,path,data,headers=None):
        from http.client import HTTPConnection
        body=json.dumps(data).encode()
        with closing(HTTPConnection('127.0.0.1',port,timeout=2)) as connection:
            connection.request('POST',path,body,headers={'Origin':f'http://127.0.0.1:{port}','Content-Type':'application/json'}|(headers or {}))
            response=connection.getresponse();payload=response.read()
            return response.status,json.loads(payload)

    def test_bad_types_are_400_not_connection_resets(self):
        with TemporaryDirectory() as folder,self.server(folder) as (port,_):
            for path in ['/search','/compare-devices','/lodging/search','/analysis/calculate']:
                for data in [None,[],{'origin':[],'destination':{},'departure':'2027-01-15'}]:
                    with self.subTest(path=path,data=data):
                        payload = {'records':[None]} if path=='/analysis/calculate' and isinstance(data,dict) else data
                        status,_=self.post(port,path,payload)
                        self.assertEqual(status,400)
            for destination in [{},[],False,0,'']:
                status,_=self.post(port,'/search',{'origin':'BCN','destination':destination,'departure':'2027-01-15'})
                self.assertEqual(status,400)
            status,_=self.post(port,'/search',{},headers={'Origin':'https://elsewhere.test'})
            self.assertEqual(status,403)
            status,_=self.post(port,'/compare-devices',{},headers={'Content-Type':'text/plain'})
            self.assertEqual(status,415)

    def test_incomplete_upload_is_bounded_and_returns_408(self):
        from http.client import HTTPConnection
        with TemporaryDirectory() as folder,self.server(folder) as (port,_):
            with closing(HTTPConnection('127.0.0.1',port,timeout=2)) as connection:
                connection.putrequest('POST','/lodging/search')
                connection.putheader('Origin',f'http://127.0.0.1:{port}')
                connection.putheader('Content-Type','application/json')
                connection.putheader('Content-Length','100')
                connection.endheaders();connection.send(b'{')
                response=connection.getresponse()
                self.assertEqual(response.status,408);response.read()

    def test_busy_lock_and_save_failure_release_lock(self):
        payload={'origin':'BCN','destination':'MAD','departure':(date.today()+timedelta(days=40)).isoformat()}
        with TemporaryDirectory() as folder,self.server(folder) as (port,lock):
            lock.acquire()
            try:
                status,_=self.post(port,'/search',payload)
                self.assertEqual(status,409)
            finally:lock.release()
            with patch('scraperflights.viewer.run_search',return_value={}),patch('scraperflights.viewer.export',side_effect=OSError('disk error')):
                for _ in range(10):
                    status,_=self.post(port,'/search',payload)
                    self.assertEqual(status,500)
                    self.assertTrue(lock.acquire(blocking=False));lock.release()
            lodging={'destination':'MTY','checkin':payload['departure'],
                     'checkout':(date.fromisoformat(payload['departure'])+timedelta(days=2)).isoformat()}
            comparison=payload|{'devices':['redmi'],'providers':['iberia-web'],'rounds':1}
            for path,data,runner,saver,report in [
                    ('/lodging/search',lodging,'run_lodging','export_lodging',{}),
                    ('/compare-devices',comparison,'compare_devices','write_json',{'id':'diag'})]:
                with patch('scraperflights.viewer.'+runner,return_value=report),patch('scraperflights.viewer.'+saver,side_effect=OSError('disk error')):
                    for _ in range(10):
                        status,_=self.post(port,path,data)
                        self.assertEqual(status,500)
                        self.assertTrue(lock.acquire(blocking=False));lock.release()

    def test_deep_json_returns_400(self):
        from http.client import HTTPConnection
        body=b'{"data":'+b'['*2000+b'0'+b']'*2000+b'}'
        with TemporaryDirectory() as folder,self.server(folder) as (port,_):
            with closing(HTTPConnection('127.0.0.1',port,timeout=2)) as connection:
                connection.request('POST','/lodging/search',body,headers={'Origin':f'http://127.0.0.1:{port}','Content-Type':'application/json'})
                response=connection.getresponse();self.assertEqual(response.status,400);response.read()


class FeedDiagnosticCases(TestCase):
    def test_disconnected_reversed_and_invalid_feeds_are_rejected(self):
        from dataclasses import asdict
        from scraperflights.connectors.feeds.file import FileFeed
        from scraperflights.http import ProviderError
        day=(date.today()+timedelta(days=40)).isoformat()
        search=Search('BCN','MAD',day,direct=False)
        first={'leg':0,'origin':'BCN','destination':'LHR','departure':day+'T08:00:00+01:00','arrival':day+'T10:00:00+01:00'}
        second={'leg':0,'origin':'LHR','destination':'MAD','departure':day+'T12:00:00+01:00'}
        row={'search':asdict(search),'reference':'demo','seller':'Example','currency':'EUR','amount':'50',
             'observed_at':now(),'segments':[first,second]}
        with TemporaryDirectory() as folder:
            path=Path(folder)/'feed.json'
            path.write_text(json.dumps([row]));self.assertEqual(len(FileFeed(path).search(search)[0]),1)
            invalid=[row|{'segments':[first,second|{'origin':'CDG'}]},
                     row|{'segments':[first,second|{'departure':day+'T09:00:00+01:00'}]},row|{'seller':[]},row|{'observed_at':[]},row|{'amount':'oops'},None]
            for bad in invalid:
                path.write_text(json.dumps([bad]))
                with self.subTest(bad=bad),self.assertRaises(ProviderError):FileFeed(path).search(search)
