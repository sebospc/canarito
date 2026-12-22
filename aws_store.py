"""The shared server's storage on DynamoDB (serverless-design.md section 2): the same methods as shared.Devices and
shared.Cells, on the one table the serverless server uses. shared.py keeps its files; Server takes these instead.

Table `canarito-server`: string keys `pk` and `sk`, TTL attribute `expires`, and one GSI `by_pos` keyed on `pos`
that projects `handle` and `device_id`. The rows this file reads or writes:

    pk / sk                     fields                                written by
    DEV#<device_id> / -         device_id, handle (sealed), pos       register, PUT device, position, gone
    POS / <lat>,<lon>           n: phones there (ADD +1 / -1)         register, position, remove
    COUNT / -                   n: every phone, for the cap           register, remove
    CELL / <token>              expires: last needed + 7 days         add, refresh
    LOGIN / <set>#<identity>    cells, up, since, heard, expires      the listener (read here only)
    RELIABILITY / -             record (JSON), version                the tick: on a change, and every 2 minutes
    PROVEN / -                  at, by                                an alert received, a canary that answered, the witness
    SETTING / witness-off       (none: the row itself)                the owner, by hand; read by the listener

Rule for every reader: a row with `expires` < now does not exist. TTL deletes only "typically within a few days".

`device_id` is "d_" and 32 hex of the key's sha256, so a request finds its row from the key in one read, and
the table keeps a hash of the key and nothing finer: the sealed handle, the rounded position and that hash,
as the privacy page says. Design section 2 also lists a `cell` field on DEV rows; it is left out, as it
follows from `pos`.
POS rows at n <= 0 stay until the daily tick deletes them (core-2); positions() skips them meanwhile.

Numbers are stored as integers only: boto3 hands them back as Decimal, and `plain` turns them into int.
"""
import decimal
import json
import secrets
import time

import appserver
import shared

TABLE = "canarito-server"


def device_id_for(key):
    return "d_" + appserver.sha(key)[:32]


def parse_place(text):
    lat, lon = text.split(",")
    return float(lat), float(lon)


class Devices:
    """shared.Devices on DEV, POS and COUNT rows. Every write goes to the table at once: nothing to flush."""

    def __init__(self, table, max_devices=shared.DEFAULT_MAX_DEVICES, clock=time.time):
        self.table, self.max_devices, self.clock = table, max_devices, clock
        # The handles the last by_pos reads returned, so a fan-out reads no row per phone.
        # ponytail: one container's view; handles() is always called on ids just read, and set_handle/remove
        # in this container drop their entry.
        self.known_handles = {}

    @staticmethod
    def _pk(device_id):
        return "DEV#" + device_id

    def _row(self, device_id):
        return self.table.get(self._pk(device_id), "-")

    def register(self, handle, position):
        """{"device_id", "device_key"}, or None when the server is full."""
        if self.table.add("COUNT", "-", 1, below=self.max_devices) is None:
            return None
        key = secrets.token_hex(32)
        device_id, place = device_id_for(key), shared.place_name(position)
        self.table.put({"pk": self._pk(device_id), "sk": "-", "device_id": device_id, "handle": handle, "pos": place})
        self.table.add("POS", place, 1)
        return {"device_id": device_id, "device_key": key}

    def by_key(self, key):
        row = self._row(device_id_for(key))
        return (row["device_id"], {"handle": row["handle"], "pos": list(parse_place(row["pos"]))}) if row else None

    def set_handle(self, device_id, handle):
        self.known_handles.pop(device_id, None)
        self.table.update(self._pk(device_id), "-", {"handle": handle})

    def set_position(self, device_id, position):
        # ponytail: three writes, not one transaction; a crash between them leaves a POS count one off. Too
        # high costs a Decider place with no phones; too low only until the daily tick recounts (core-2).
        row, place = self._row(device_id), shared.place_name(position)
        if row is None or row["pos"] == place or not self.table.update(self._pk(device_id), "-", {"pos": place}):
            return
        self.table.add("POS", row["pos"], -1)
        self.table.add("POS", place, 1)

    def flush(self):
        pass

    def remove(self, device_id, only_if_handle=None):
        self.known_handles.pop(device_id, None)
        row = self.table.delete(self._pk(device_id), "-", only_if={"handle": only_if_handle} if only_if_handle else None)
        if row is not None:
            self.table.add("COUNT", "-", -1)
            self.table.add("POS", row["pos"], -1)

    def forget(self, device_id, handle):
        """The relay called `handle` dead: remove the phone, unless it sent a new handle since. One conditional
        delete: by_pos is eventually consistent, so the handle the fan-out used may already be an old one."""
        self.remove(device_id, only_if_handle=handle)

    def count(self):
        row = self.table.get("COUNT", "-")
        return row["n"] if row else 0

    def positions(self):
        """(version, every position with a phone). The version changes when the set does, as in shared.Devices."""
        places = sorted(parse_place(row["sk"]) for row in self.table.query("POS") if row["n"] > 0)
        return hash(tuple(places)), places

    def _remember(self, rows):
        self.known_handles.update({row["device_id"]: row.get("handle") for row in rows})
        return [row["device_id"] for row in rows]

    def ids_at(self, position):
        return self._remember(self.table.by_pos(shared.place_name(position)))

    def ids(self):
        return self._remember(self.table.all_devices())

    def handles(self, device_ids):
        found = {}
        for device_id in device_ids:
            handle = self.known_handles.get(device_id)
            if handle is None:
                row = self._row(device_id)
                handle = row.get("handle") if row else None
            if handle:
                found[device_id] = handle
        return found


class Cells:
    """shared.Cells on CELL rows: what the listener must listen to. A cell stays 7 days after the last phone in or
    next to it left (shared.CELL_KEEP_S), then TTL deletes it and `tokens` stops returning it before that."""

    def __init__(self, table, clock=time.time):
        self.table, self.clock = table, clock
        self.expires = {}  # token -> expires, as last written or read here

    def _need(self, tokens):
        # A cell good for 6 more days is left alone: each write costs capacity, and the daily refresh comes first.
        expires = int(self.clock() + shared.CELL_KEEP_S)
        for token in sorted(tokens):
            if self.expires.get(token, 0) > expires - shared.DAY_S:
                continue
            self.table.put({"pk": "CELL", "sk": token, "expires": expires})
            self.expires[token] = expires

    def add(self, position):
        """A phone is here now."""
        self._need(shared.cells_around(*position))

    def refresh(self, positions):
        """Every position with a phone: their cells are needed now; the rest age out. Returns how many positions
        were skipped."""
        self.expires = {row["sk"]: row["expires"] for row in self.table.query("CELL")}
        tokens, skipped = shared.cells_for(positions)
        self._need(tokens)
        return skipped

    def tokens(self):
        now = self.clock()
        return {row["sk"] for row in self.table.query("CELL") if row["expires"] >= now}


class Reliability:
    """appserver.ReliabilityFiles on two rows. The alert stream and the canary write PROVEN while the tick writes
    RELIABILITY, so neither undoes the other."""

    def __init__(self, table):
        self.table, self.version = table, 0

    def read(self):
        row = self.table.get("RELIABILITY", "-")
        self.version = row["version"] if row else 0
        return json.loads(row["record"]) if row else None

    def write(self, record):
        # Refused when a tick that overlaps this one wrote first: its look is as good, and the next is a minute away.
        self.table.put_versioned({"pk": "RELIABILITY", "sk": "-", "version": self.version + 1,
                                  "record": json.dumps(record, separators=(",", ":"))})

    def read_proof(self):
        row = self.table.get("PROVEN", "-")
        return {"at": row["at"], "by": row["by"]} if row else None

    def write_proof(self, proof):
        self.table.put({"pk": "PROVEN", "sk": "-", **proof})


def listener_state(table, started, now):
    """shared.ListenerState from the LOGIN rows the listener writes. A row past `expires` is a run that died
    without its last line: it does not exist, or one crash would read as a channel down for days."""
    state = shared.ListenerState(started)
    for row in table.query("LOGIN"):
        if row["expires"] < now:
            continue
        state.identities[row["sk"]] = {"cells": set(row.get("cells") or ()), "up": bool(row["up"]),
                                       "since": row["since"], "heard": row["heard"]}
    return state


class FakeTable:
    """The table in memory, for tests: the same calls as DynamoTable, answered as DynamoDB would."""

    def __init__(self):
        self.rows = {}  # (pk, sk) -> item

    def get(self, pk, sk):
        row = self.rows.get((pk, sk))
        return dict(row) if row else None

    def put(self, item):
        self.rows[(item["pk"], item["sk"])] = dict(item)

    def update(self, pk, sk, values):
        """Sets fields of a row that exists; False when there is none."""
        if (pk, sk) not in self.rows:
            return False
        self.rows[(pk, sk)].update(values)
        return True

    def delete(self, pk, sk, only_if=None):
        """The old row, or None when there was none or a field in `only_if` differs (nothing deleted then)."""
        row = self.rows.get((pk, sk))
        if row is None or any(row.get(name) != value for name, value in (only_if or {}).items()):
            return None
        return self.rows.pop((pk, sk))

    def put_versioned(self, item):
        """Writes `item` only if the row's `version` is still item["version"] - 1 (no row counts as 0)."""
        if self.rows.get((item["pk"], item["sk"]), {}).get("version", 0) != item["version"] - 1:
            return False
        self.put(item)
        return True

    def put_if(self, item, name, old):
        """Writes `item` only if the row's `name` is still `old` (None: no row, or a row without it)."""
        if self.rows.get((item["pk"], item["sk"]), {}).get(name) != old:
            return False
        self.put(item)
        return True

    def add(self, pk, sk, delta, below=None):
        """ADD n; refused (None) when n is already `below` or more. Returns the new n."""
        row = self.rows.get((pk, sk), {"pk": pk, "sk": sk, "n": 0})
        if below is not None and row["n"] >= below:
            return None
        self.rows[(pk, sk)] = {**row, "n": row["n"] + delta}
        return row["n"] + delta

    def query(self, pk):
        return [dict(row) for (row_pk, _), row in sorted(self.rows.items()) if row_pk == pk]

    def by_pos(self, place):
        return [self._indexed(row) for row in self.rows.values() if row.get("pos") == place]

    def all_devices(self):
        return [self._indexed(row) for row in self.rows.values() if "pos" in row]

    @staticmethod
    def _indexed(row):
        """What the by_pos index holds: its key, the projected fields and the table's keys."""
        return {name: row[name] for name in ("pk", "sk", "pos", "device_id", "handle") if name in row}


def plain(item):
    """boto3 reads every number as Decimal; this table stores integers only."""
    if item is None:
        return None
    return {name: int(value) if isinstance(value, decimal.Decimal) else value for name, value in item.items()}


class DynamoTable:
    """The real table through boto3, which the Lambda runtime ships. Not installed on this PC: imported here, and
    tests use FakeTable. `client_args` reach boto3.resource, e.g. endpoint_url for DynamoDB Local."""

    def __init__(self, name=TABLE, **client_args):
        import boto3
        self.table = boto3.resource("dynamodb", **client_args).Table(name)
        self.refused = self.table.meta.client.exceptions.ConditionalCheckFailedException

    @staticmethod
    def _key(pk, sk):
        return {"pk": pk, "sk": sk}

    def get(self, pk, sk):
        # Consistent: a status read right after register must find the phone.
        return plain(self.table.get_item(Key=self._key(pk, sk), ConsistentRead=True).get("Item"))

    def put(self, item):
        self.table.put_item(Item=item)

    def update(self, pk, sk, values):
        names = {f"#f{index}": name for index, name in enumerate(values)}
        expression = "SET " + ", ".join(f"#f{index} = :v{index}" for index in range(len(values)))
        try:
            self.table.update_item(Key=self._key(pk, sk), UpdateExpression=expression,
                                   ConditionExpression="attribute_exists(pk)", ExpressionAttributeNames=names,
                                   ExpressionAttributeValues={f":v{index}": value for index, value in enumerate(values.values())})
        except self.refused:
            return False
        return True

    def delete(self, pk, sk, only_if=None):
        arguments = {"Key": self._key(pk, sk), "ReturnValues": "ALL_OLD"}
        if only_if:
            arguments["ConditionExpression"] = " AND ".join(f"#c{index} = :c{index}" for index in range(len(only_if)))
            arguments["ExpressionAttributeNames"] = {f"#c{index}": name for index, name in enumerate(only_if)}
            arguments["ExpressionAttributeValues"] = {f":c{index}": value for index, value in enumerate(only_if.values())}
        try:
            return plain(self.table.delete_item(**arguments).get("Attributes"))
        except self.refused:
            return None

    def put_versioned(self, item):
        old = item["version"] - 1
        arguments = {"Item": item, "ConditionExpression": "attribute_not_exists(pk)" if old == 0 else "#v = :old"}
        if old:
            arguments.update(ExpressionAttributeNames={"#v": "version"}, ExpressionAttributeValues={":old": old})
        try:
            self.table.put_item(**arguments)
        except self.refused:
            return False
        return True

    def put_if(self, item, name, old):
        arguments = {"Item": item, "ExpressionAttributeNames": {"#n": name}}
        if old is None:
            arguments["ConditionExpression"] = "attribute_not_exists(#n)"
        else:
            arguments.update(ConditionExpression="#n = :old", ExpressionAttributeValues={":old": old})
        try:
            self.table.put_item(**arguments)
        except self.refused:
            return False
        return True

    def add(self, pk, sk, delta, below=None):
        arguments = {"Key": self._key(pk, sk), "UpdateExpression": "ADD #n :delta", "ReturnValues": "UPDATED_NEW",
                     "ExpressionAttributeNames": {"#n": "n"}, "ExpressionAttributeValues": {":delta": delta}}
        if below is not None:
            arguments["ConditionExpression"] = "attribute_not_exists(#n) OR #n < :below"
            arguments["ExpressionAttributeValues"][":below"] = below
        try:
            return int(self.table.update_item(**arguments)["Attributes"]["n"])
        except self.refused:
            return None

    def _pages(self, call, **arguments):
        while True:
            page = call(**arguments)
            yield from (plain(item) for item in page.get("Items", ()))
            if "LastEvaluatedKey" not in page:
                return
            arguments["ExclusiveStartKey"] = page["LastEvaluatedKey"]

    def query(self, pk):
        return list(self._pages(self.table.query, KeyConditionExpression="pk = :pk",
                                ExpressionAttributeValues={":pk": pk}, ConsistentRead=True))

    def by_pos(self, place):
        return list(self._pages(self.table.query, IndexName="by_pos", KeyConditionExpression="#pos = :pos",
                                ExpressionAttributeNames={"#pos": "pos"}, ExpressionAttributeValues={":pos": place}))

    def all_devices(self):
        return list(self._pages(self.table.scan, IndexName="by_pos"))
