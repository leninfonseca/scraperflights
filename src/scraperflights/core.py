from dataclasses import dataclass, field, asdict, replace
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
import hashlib
import json
import sqlite3
from .airports import AIRPORTS


def now():
    return datetime.now(timezone.utc).isoformat()


def money(value):
    if isinstance(value, bool) or len(str(value)) > 128:
        raise ValueError('Invalid price')
    try:
        result = Decimal(str(value))
    except (InvalidOperation, TypeError) as exc:
        raise ValueError('Invalid price') from exc
    if not result.is_finite() or not 0 <= result <= Decimal('1e12'):
        raise ValueError('Invalid price')
    return result


@dataclass(frozen=True)
class Search:
    origin: str
    destination: str
    departure: str
    return_date: str | None = None
    adults: int = 1
    cabin_bags: int = 0
    checked_bags: int = 0
    direct: bool = True
    currency: str = 'EUR'

    def __post_init__(self):
        if (not isinstance(self.origin, str) or not isinstance(self.destination, str)
                or self.origin not in AIRPORTS or self.destination not in AIRPORTS or self.origin == self.destination):
            raise ValueError('Choose two different airports from BCN, MAD and MTY')
        def canonical(value):
            if not isinstance(value, str):
                raise ValueError('Use dates in YYYY-MM-DD format')
            parsed = date.fromisoformat(value)
            if parsed.isoformat() != value:
                raise ValueError('Use dates in YYYY-MM-DD format')
            return parsed
        dep = canonical(self.departure)
        if dep < datetime.now(timezone.utc).date():
            raise ValueError('Departure is in the past')
        if self.return_date is not None and canonical(self.return_date) < dep:
            raise ValueError('Return precedes departure')
        if (any(type(value) is not int for value in (self.adults, self.cabin_bags, self.checked_bags))
                or not 1 <= self.adults <= 9 or not 0 <= self.cabin_bags <= 9 or not 0 <= self.checked_bags <= 9):
            raise ValueError('Traveler and baggage counts must be integers in range')
        if type(self.direct) is not bool:
            raise ValueError('Direct must be a boolean')
        if self.currency != 'EUR':
            raise ValueError('Initial implementation compares EUR only')


@dataclass
class Offer:
    provider: str
    reference: str
    seller: str
    segments: list[dict]
    amount: str
    currency: str
    observed_at: str = field(default_factory=now)
    verified_at: str | None = None
    total: str | None = None
    warnings: list[str] = field(default_factory=list)
    link: str | None = None
    sandbox: bool = False
    baggage: dict = field(default_factory=dict)
    transport_mode: str = 'flight'
    journey_leg: str = 'unspecified'
    # Provider payload is ephemeral, never exported or persisted.
    raw: dict = field(default_factory=dict, repr=False)

    def public(self):
        return {k: v for k, v in asdict(self).items() if k != 'raw'}

    def key(self):
        return hashlib.sha256(json.dumps([self.provider, self.reference, self.seller,
            self.segments, self.baggage, self.currency, self.transport_mode, self.journey_leg], sort_keys=True).encode()).hexdigest()


def aware_time(value):
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
        return parsed.astimezone(timezone.utc) if parsed.tzinfo is not None else None
    except (ValueError, OverflowError):
        return None


def eligible(offer, search, sellers, ttl=300):
    reasons = list(offer.warnings)
    if offer.sandbox:
        reasons.append('sandbox')
    review = sellers.get(offer.seller, {}) if isinstance(sellers,dict) else {}
    if not isinstance(review,dict):
        review = {}
    if review.get('status') != 'approved':
        reasons.append('seller_reputation_unapproved')
    else:
        try:
            age = (date.today() - date.fromisoformat(review['reviewed_at'])).days
            if not 0 <= age <= 90 or not review.get('evidence_url'):
                reasons.append('seller_review_expired')
        except (ValueError, KeyError, TypeError):
            reasons.append('seller_review_missing')
    if offer.total is None:
        reasons.append('total_incomplete')
    verified = aware_time(offer.verified_at)
    age = (datetime.now(timezone.utc) - verified).total_seconds() if verified is not None else None
    if age is None or not 0 <= age <= ttl:
        reasons.append('not_freshly_revalidated')
    if offer.currency != search.currency:
        reasons.append('currency_mismatch')
    return sorted(set(reasons))


def rank(offers, search, sellers):
    versions = {}
    for offer in offers:
        versions.setdefault(offer.key(), []).append(offer)
    unique = []
    minimum_time = datetime.min.replace(tzinfo=timezone.utc)
    for candidates in versions.values():
        latest = max(aware_time(item.observed_at) or minimum_time for item in candidates)
        current = [item for item in candidates if (aware_time(item.observed_at) or minimum_time) == latest]
        prices = {(money(item.amount), money(item.total) if item.total is not None else None) for item in current}
        if len(prices) > 1:
            # Equal identity/time with different prices is ambiguous, not a cheap winner.
            unique.extend(replace(item, warnings=list(item.warnings) + ['conflicting_duplicate_reference']) for item in current)
        else:
            unique.append(max(current, key=lambda item: aware_time(item.verified_at) or minimum_time))
    accepted, pending = [], []
    for o in unique:
        reasons = eligible(o, search, sellers)
        item = o.public() | {'exclusion_reasons': reasons}
        (pending if reasons else accepted).append(item)
    accepted.sort(key=lambda x: (money(x['total']), x['seller']))
    pending.sort(key=lambda x: money(x['amount']))
    return accepted, pending


class Store:
    def __init__(self, path):
        self.db = sqlite3.connect(path)
        self.db.execute('CREATE TABLE IF NOT EXISTS runs (id TEXT PRIMARY KEY, payload TEXT NOT NULL)')
        self.db.execute('CREATE TABLE IF NOT EXISTS observations (run_id TEXT, ordinal INTEGER, payload TEXT, PRIMARY KEY(run_id,ordinal))')

    def save(self, run):
        with self.db:
            self.db.execute('INSERT INTO runs VALUES (?,?)', (run['id'], json.dumps(run)))
            for i, o in enumerate(run['observations']):
                self.db.execute('INSERT INTO observations VALUES (?,?,?)', (run['id'], i, json.dumps(o)))

    def history(self, limit=20):
        return [json.loads(r[0]) for r in self.db.execute('SELECT payload FROM runs ORDER BY rowid DESC LIMIT ?', (limit,))]
