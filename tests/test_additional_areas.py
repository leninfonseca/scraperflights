"""Independent cases: wire format, price evidence and non-browser UI state."""
from datetime import date,timedelta
from email.message import Message
from http.client import IncompleteRead
from io import BytesIO
from unittest import TestCase
from unittest.mock import patch
import json
from scraperflights.connectors.web.vueling import VuelingWeb
from scraperflights.http import Client,ProviderError
from scraperflights.lodging.extract import euro,html_properties
from scraperflights.lodging.models import LodgingSearch
from scraperflights.lodging.service import run_lodging
from scraperflights.cli import run_search
from scraperflights.core import Search


class Response(BytesIO):
    def __init__(self,body,encoding=None):
        super().__init__(body);self.status=200;self.headers=Message()
        self.headers['Content-Type']='text/html; charset=utf-8'
        if encoding:self.headers['Content-Encoding']=encoding


class AdditionalAreas(TestCase):
    def test_invalid_deflate_and_gzip_are_provider_errors(self):
        payload=b'\x1f\x8b\x08\x00'+b'\x00'*6+b'\xff'*16
        for body in [payload,b'not gzip',payload[:8]]:
            with self.subTest(body=body),patch('scraperflights.connectors.web.vueling.urlopen',return_value=Response(body,'gzip')):
                with self.assertRaisesRegex(ProviderError,'web_invalid_compression'):
                    VuelingWeb(Client()).fetch('https://example.test/')

    def test_truncated_wire_response_is_controlled(self):
        response=Response(b'')
        response.read=lambda size:(_ for _ in ()).throw(IncompleteRead(b'<html>',40))
        with patch('scraperflights.connectors.web.vueling.urlopen',return_value=response):
            with self.assertRaisesRegex(ProviderError,'web_incomplete_response'):
                VuelingWeb(Client()).fetch('https://example.test/')

    def test_next_provider_runs_after_corrupt_gzip(self):
        day=(date.today()+timedelta(days=40)).isoformat()
        html=f'<article><div class="cards-block-column--article__content-dates--start"><span class="iata">MAD</span><span class="iata">BCN</span>{day} Solo ida 20 €</div></article>'
        with patch('scraperflights.connectors.web.vueling.urlopen',side_effect=[Response(b'broken','gzip'),Response(html.encode())]):
            report=run_search(Search('MAD','BCN',day),['vueling-web','iberia-web'],{},budget=2)
        self.assertEqual(report['sources'][0]['error'],'web_invalid_compression')
        self.assertEqual(report['sources'][1]['status'],'indicative')
        self.assertEqual(report['lowest_dated_reference']['amount'],'20')

    def test_multiple_or_range_prices_are_not_arbitrarily_selected(self):
        for text in ['120 € 80 €','80 € 120 €','72 € - 90 €','72€-90€','€72–€90']:
            with self.subTest(text=text):self.assertIsNone(euro(text))
        for text in ['€ 1.234,56','1,234.56 EUR','1\u202f234,56 €']:
            self.assertEqual(str(euro(text)),'1234.56')
        self.assertEqual(str(euro('€72 (72 EUR)')),'72')

    def test_general_hotel_price_cannot_inherit_invalid_offer_conditions(self):
        day=date.today()+timedelta(days=40)
        stay=LodgingSearch('MTY',day.isoformat(),(day+timedelta(days=5)).isoformat())
        offer={'price':'bad','priceCurrency':'USD','priceBasis':'stay','checkinDate':stay.checkin,'checkoutDate':stay.checkout,
               'adults':1,'rooms':1,'identifier':'invalid-offer'}
        hotel={'@type':'Hotel','name':'Example','url':'https://www.booking.com/hotel/mx/example.html','priceRange':'72 €','offers':offer}
        html='<script type="application/ld+json">'+json.dumps(hotel)+'</script>'
        report=run_lodging(stay,['booking'],fetch=lambda p,u:html)
        row=report['observations'][0]
        self.assertEqual(row['amount'],'72');self.assertEqual(row['price_basis'],'unknown')
        self.assertEqual(row['scope'],'undated_reference');self.assertIsNone(row['checkin'])
        self.assertIsNone(row['adults']);self.assertEqual(row['rate_id'],'')
        self.assertEqual(row['price_text'],'72 €');self.assertIsNone(report['lowest_comparable_reference'])


class AnalysisStateTests(TestCase):
    def test_analysis_state_without_browser(self):
        import shutil,subprocess
        from pathlib import Path
        node=shutil.which('node')
        if node is None:self.skipTest('Node.js no está instalado; las pruebas Python siguen disponibles.')
        root=Path(__file__).resolve().parents[1]
        for scenario in ['clear','clear-error','clear-upload','filter']:
            with self.subTest(scenario=scenario):
                result=subprocess.run([node,str(root/'tests/js/analysis_state.cjs'),
                    str(root/'src/scraperflights/dashboard/analysis.js'),scenario],capture_output=True,text=True,timeout=5)
                self.assertEqual(result.returncode,0,result.stderr)
                self.assertIn('"ok":true',result.stdout)
