"""Import provider-supplied snapshots from local JSON or CSV files."""
from csv import DictReader, Error as CSVError
from dataclasses import asdict
from datetime import datetime, timezone
from io import StringIO
from zoneinfo import ZoneInfo
import json

from ...core import Offer, money, aware_time
from ...airports import AIRPORTS
from ...http import ProviderError


class FileFeed:
    name = 'file-feed'

    def __init__(self, path):
        self.path = path

    def ready(self):
        return self.path is not None

    def search(self, search):
        try:
            if self.path.stat().st_size > 8 * 1024 * 1024:
                raise ProviderError('feed_too_large')
            with self.path.open(encoding='utf-8-sig', newline='') as file:
                if self.path.suffix.lower() == '.csv':
                    rows = [
                        dict(row, search=json.loads(row['search']), segments=json.loads(row['segments']))
                        for row in DictReader(file)
                    ]
                elif self.path.suffix.lower() == '.json':
                    rows = json.load(file)
                else:
                    raise ProviderError('feed_extension_unsupported')
        except (CSVError, UnicodeError, RecursionError, ValueError, KeyError, TypeError):
            raise ProviderError('feed_invalid_format') from None
        except OSError:
            raise ProviderError('feed_read_error') from None
        if not isinstance(rows, list):
            raise ProviderError('feed_expected_array')
        if len(rows) > 20000:
            raise ProviderError('feed_too_many_rows')
        results = []
        profile = asdict(search)
        for row in rows:
            if not isinstance(row, dict):
                raise ProviderError('feed_invalid_offer')
            if row.get('search') != profile:
                continue
            if (not all(isinstance(row.get(key),str) and row[key].strip() for key in ('reference','seller'))
                    or not isinstance(row.get('segments'),list) or not 1 <= len(row['segments']) <= 64
                    or not all(isinstance(segment,dict) and type(segment.get('leg')) is int for segment in row['segments'])
                    or row.get('currency') != search.currency):
                raise ProviderError('feed_invalid_offer')
            legs = [(search.origin, search.destination, search.departure)]
            if search.return_date:
                legs.append((search.destination, search.origin, search.return_date))
            if {segment['leg'] for segment in row['segments']} != set(range(len(legs))):
                raise ProviderError('feed_itinerary_mismatch')
            for leg, (origin, destination, day) in enumerate(legs):
                segments = [segment for segment in row['segments'] if segment['leg'] == leg]
                first = aware_time(segments[0].get('departure'))
                if first is None:
                    raise ProviderError('feed_invalid_timestamp')
                if (segments[0].get('origin'), segments[-1].get('destination'),
                        first.astimezone(ZoneInfo(AIRPORTS[origin]['timezone'])).date().isoformat()) != (origin, destination, day):
                    raise ProviderError('feed_itinerary_mismatch')
                if search.direct and len(segments) != 1:
                    raise ProviderError('feed_itinerary_mismatch')
                for index, segment in enumerate(segments):
                    departure = aware_time(segment.get('departure'))
                    arrival = aware_time(segment.get('arrival')) if segment.get('arrival') is not None else None
                    if departure is None or (segment.get('arrival') is not None and (arrival is None or arrival < departure)):
                        raise ProviderError('feed_invalid_timestamp')
                    if index:
                        previous = segments[index - 1]
                        boundary = aware_time(previous.get('arrival') or previous.get('departure'))
                        if previous.get('destination') != segment.get('origin') or departure < boundary:
                            raise ProviderError('feed_itinerary_mismatch')
            observed = aware_time(row.get('observed_at'))
            if observed is None or observed > datetime.now(timezone.utc):
                raise ProviderError('feed_invalid_timestamp')
            try:
                price = str(money(row.get('amount')))
            except ValueError as exc:
                raise ProviderError('feed_invalid_offer') from exc
            results.append(Offer(self.name, row['reference'], row['seller'], row['segments'],
                                 price, row['currency'],
                                 observed_at=observed.astimezone(timezone.utc).isoformat(),
                                 warnings=['imported_snapshot', 'checkout_unverified']))
        return results, 'imported'

    def refresh(self, offer, search):
        raise ProviderError('revalidation_unsupported')
