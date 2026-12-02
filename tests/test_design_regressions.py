"""Regressions for lost offers, incomparable history and interrupted exports."""
from datetime import date,timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
import json
from scraperflights.analysis.metrics import normalize,analyze
from scraperflights.analysis.service import handle
from scraperflights.lodging.extract import html_properties
from scraperflights.lodging.models import LodgingSearch
from scraperflights.lodging.service import run_lodging
from scraperflights.lodging.catalog import AUTOMATIC,search_url
from scraperflights.reports import atomic_text,write_csv
from scraperflights.connectors.web.vueling import VuelingWeb
from scraperflights.connectors.web.mexico import AustrianWeb
from scraperflights.connectors.web.ground import OmioTrainWeb
from scraperflights.cli import run_search
from scraperflights.core import Search
from scraperflights.http import ProviderError


def schema(data):
    return '<script type="application/ld+json">'+json.dumps(data)+'</script>'


class DesignRegressions(TestCase):
    def setUp(self):
        day=date.today()+timedelta(days=40)
        self.stay=LodgingSearch('MTY',day.isoformat(),(day+timedelta(days=5)).isoformat())
        self.hotel={'@type':'Hotel','name':'Example','url':'https://www.booking.com/hotel/mx/example.html'}

    def test_distinct_hotel_prices_currencies_and_rate_ids_survive(self):
        offer={'@type':'Offer','price':100,'priceCurrency':'EUR','priceBasis':'stay',
               'checkinDate':self.stay.checkin,'checkoutDate':self.stay.checkout,'adults':1,'rooms':1}
        offers=[offer,offer,offer|{'price':50},offer|{'priceCurrency':'USD'},offer|{'identifier':'refundable'}]
        html=schema(self.hotel|{'offers':offers})
        report=run_lodging(self.stay,['booking'],fetch=lambda p,u:html)
        self.assertEqual(len(report['observations']),4)
        self.assertEqual(report['lowest_comparable_reference']['amount'],'50')
        self.assertEqual(len(report['comparable_stays']),3)

    def test_hidden_and_crossed_out_prices_do_not_win(self):
        html='<div data-testid="property-card"><a href="/hotel/mx/a.html"><h3>Example</h3></a><span data-testid="price-and-discounted-price"><del>€ 100</del><b style="display: none">€ 1</b><span>€ 80</span></span></div>'
        rows=html_properties(html,'booking',self.stay,search_url('booking',self.stay))
        self.assertEqual(rows[0]['amount'],'80')

    def test_trip_card_does_not_assume_nightly_unit(self):
        html='<a class="Template-Grid-Hotel-Cards-hotel-card" href="https://es.trip.com/hotels/test/"><h3>Example</h3><div class="Template-Grid-Hotel-Cards-hotel-price">3 noches 210 €</div></a>'
        row=html_properties(html,'tripcom',self.stay,search_url('tripcom',self.stay))[0]
        self.assertEqual(row['price_basis'],'unknown')
        self.assertEqual(row['amount'],'210')

    def test_expired_property_offer_excluded(self):
        html=schema(self.hotel|{'offers':{'price':10,'priceCurrency':'EUR','priceValidUntil':'2000-01-01'}})
        self.assertEqual(html_properties(html,'booking',self.stay,search_url('booking',self.stay)),[])

    def test_default_budget_covers_every_selected_source(self):
        calls=[]
        def fetch(reader,url):
            if reader.client.calls>=reader.client.budget:raise ProviderError('request_budget_exhausted')
            reader.client.calls+=1;calls.append(url)
            return '<html></html>'
        with patch.object(VuelingWeb,'fetch',fetch):report=run_lodging(self.stay)
        self.assertEqual(len(calls),len(AUTOMATIC))
        self.assertTrue(all(source['status']!='error' for source in report['sources']))

    def test_new_trabber_cards_are_property_scoped(self):
        html='<div>FAQ desde 1 €</div><div class="box result-item type-hotel"><h2><a href="/hoteles/mexico-mx/monterrey-3995465/example-1/">Example</a></h2><div title="Valoración: 9.4 / 10" class="score">9.4</div><div class="price">111 €</div></div>'
        rows=html_properties(html,'trabber',self.stay,search_url('trabber',self.stay))
        self.assertEqual(len(rows),1);self.assertEqual(rows[0]['amount'],'111')
        self.assertEqual(rows[0]['rating_10'],9.4);self.assertEqual(rows[0]['price_basis'],'unknown')

    def test_direct_and_stops_and_unknown_are_separate_series(self):
        row={'amount':'100','observed_at':'2026-12-01T10:00:00Z','origin':'BCN','destination':'MTY',
             'departure':self.stay.checkin,'currency':'EUR','transport_mode':'flight','scope':'indicative_dated_reference'}
        accepted,rejected=normalize([row|{'direct':True},row|{'direct':False},row],source='test')
        self.assertFalse(rejected)
        groups=analyze(accepted)['groups']
        self.assertEqual({group['direct'] for group in groups},{'true','false','unknown'})
        self.assertEqual(len(groups),3)
        self.assertTrue(all(group['change_pct'] is None for group in groups))

    def test_invalid_analysis_row_gives_validation_error(self):
        with self.assertRaises(ValueError):
            handle('/analysis/calculate',{'records':[None,{}]},Path('.'),None)
        with self.assertRaises(ValueError):normalize([],mapping='not-an-object')

    def test_atomic_write_preserves_previous_file_on_failure(self):
        with TemporaryDirectory() as folder:
            path=Path(folder)/'report.json';path.write_text('old')
            with patch('scraperflights.reports.os.replace',side_effect=OSError('disk error')):
                with self.assertRaises(OSError):atomic_text(path,'new')
            self.assertEqual(path.read_text(),'old')
            self.assertEqual(list(Path(folder).glob('*.tmp')),[])
            atomic_text(path,'complete');self.assertEqual(path.read_text(),'complete')
            csv=Path(folder)/'x.csv';write_csv(csv,[{'property':'=formula','amount':'42'}],['property','amount'])
            self.assertIn("'=formula",csv.read_text(encoding='utf-8-sig'))

    def test_malformed_ground_row_does_not_abort_valid_neighbor(self):
        search=Search('BCN','MAD',self.stay.checkin)
        bad={'@type':'TrainTrip','potentialAction':None,'offers':None,'provider':None}
        good={'@type':'TrainTrip','potentialAction':{'fromLocation':{'name':'Barcelona'},'toLocation':{'name':'Madrid'}},
              'departureTime':self.stay.checkin+'T10:00:00+01:00','offers':{'price':30,'priceCurrency':'EUR'},
              'provider':None,'departureStation':None,'arrivalStation':None}
        with patch.object(OmioTrainWeb,'fetch',return_value=schema([bad,good])):
            report=run_search(search,['omio-train-web'],{})
        self.assertEqual(len(report['observations']),1)

    def test_austrian_route_minimum_is_not_a_dated_flight(self):
        search=Search('BCN','MTY',self.stay.checkin,direct=False)
        product={'@type':'Product','name':'Flight Barcelona-Monterrey','brand':{'name':'Austrian Airlines'},
                 'offers':{'@type':'Offer','price':660,'priceCurrency':'EUR'}}
        with patch.object(AustrianWeb,'fetch',return_value=schema(product)):
            report=run_search(search,['austrian-web'],{})
        self.assertEqual(len(report['observations']),1);self.assertIsNone(report['lowest_dated_reference'])

    def test_hotels_barcelona_destination_identifier(self):
        stay=LodgingSearch('BCN',self.stay.checkin,self.stay.checkout)
        self.assertIn('/de444495/',search_url('hotels',stay))
        self.assertNotIn('/de453494/',search_url('hotels',stay))

    def test_redirect_diagnostics_omit_query_parameters(self):
        from email.message import Message
        from io import BytesIO
        from scraperflights.http import Client
        response=BytesIO(b'<html>homepage</html>')
        response.headers=Message();response.headers['Content-Type']='text/html'
        response.status=200
        response.geturl=lambda:'https://example.test/?tracking=private'
        reader=VuelingWeb(Client())
        with patch('scraperflights.connectors.web.vueling.urlopen',return_value=response):
            reader.fetch('https://example.test/hotels?checkin=2027-01-15')
        self.assertTrue(reader.fetch_diagnostics['redirected'])
        self.assertEqual(reader.fetch_diagnostics['final_path'],'/')
        self.assertNotIn('private',str(reader.fetch_diagnostics))
