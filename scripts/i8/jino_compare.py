"""Read-only comparison of two independent Monino stores, plus a legacy writer fence."""
import hashlib
import json
from pathlib import Path
import re
import time

SCHEMA = '21743a21d40f5ca38a268bb74ceae454a137e34ba023d1c2f44be63472d20edf'
PROJECTS = ('monino-tools-nginx', 'monino-tools-infra')


def require(ok, reason):
    if not ok:
        raise RuntimeError(reason)


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def content(dump):
    """Compare COPY multisets including empty tables, duplicates and sequence call state."""
    lines = iter(dump.split('\n'))
    tables, sequences = {}, []
    for line in lines:
        if line.startswith('COPY '):
            require(line not in tables and line.endswith(' FROM stdin;'), 'unexpected COPY')
            rows = []
            for row in lines:
                if row == r'\.':
                    break
                rows.append(digest(row.encode()))
            else:
                raise RuntimeError('incomplete COPY')
            tables[line] = sorted(rows)
        elif line.startswith('SELECT pg_catalog.setval('):
            sequences.append(line)
        elif line.startswith(('INSERT ', 'UPDATE ', 'SELECT pg_catalog.lo_', 'SELECT pg_catalog.lowrite')):
            raise RuntimeError('unsupported dump object')
    require(tables and sequences, 'missing data sections')
    return tables, sorted(sequences)


def media(root, deadline):
    result = {}
    require(root.is_absolute() and root.resolve(strict=True) == root, 'unsafe volume')
    for path in root.rglob('*'):
        require(time.monotonic() < deadline, 'comparison timeout')
        require(not path.is_symlink(), 'linked media')
        if path.is_dir():
            continue
        require(path.is_file() and path.stat().st_nlink == 1, 'unexpected media')
        h = hashlib.sha256()
        with path.open('rb') as f:
            for block in iter(lambda: f.read(262144), b''):
                require(time.monotonic() < deadline, 'media timeout')
                h.update(block)
        result[path.relative_to(root).as_posix()] = h.hexdigest()
    require(result, 'empty media')
    return result


def snapshot(docker, db, root, deadline):
    def query(cmd):
        require(time.monotonic() < deadline, 'comparison timeout')
        return docker('exec', '-e', 'PGOPTIONS=-c default_transaction_read_only=on -c lock_timeout=1500',
                      db, 'sh', '-ec', cmd+' -U "$POSTGRES_USER" -d "$POSTGRES_DB"')
    idle = """psql -XAtq -v ON_ERROR_STOP=1 -c "SELECT
      (SELECT count(*) FROM pg_stat_activity WHERE datname=current_database()
       AND pid<>pg_backend_pid() AND backend_type='client backend' AND state IS DISTINCT FROM 'idle')
      + (SELECT count(*) FROM pg_prepared_xacts WHERE database=current_database())" """
    for _ in range(10):
        if query(idle) == '0':
            break
        time.sleep(.15)
    else:
        raise RuntimeError('transactions in flight')
    schema = query('pg_dump -s -O -x')
    fp = digest('\n'.join(line for line in schema.splitlines()
                          if not line.startswith(('\\restrict ', '\\unrestrict ', '-- Dumped '))).encode())
    tables, seq = content(query('pg_dump -a -O -x'))
    files = media(root, deadline)
    return fp, tables, seq, files


class Fence:
    """Only the old API and pgAdmin may be paused. The candidate ingress stays frozen."""
    def __init__(self, docker, ids, *, projects=PROJECTS, schema=SCHEMA):
        self.docker, self.ids, self.projects, self.schema = docker, ids, projects, schema
        self.writers = ['api', 'pgadmin'] if projects == PROJECTS or 'pgadmin' in ids else ['api']
        require(set(ids) == {'postgres','api','new_db','new_api',*self.writers}
                and len(set(ids.values())) == len(ids)
                and all(re.fullmatch('[0-9a-f]{64}', cid) for cid in ids.values()), 'invalid stores')
        self.baseline = None

    def inspect(self, keys=None):
        keys = keys or self.ids
        rows = json.loads(self.docker('inspect', *(self.ids[k] for k in keys)))
        items = dict(zip(keys, rows))
        require(len(items) == len(keys), 'missing service')
        for key, item in items.items():
            project = self.projects[int(key.startswith('new_'))]
            service = {'new_db':'postgres','new_api':'api'}.get(key,key)
            labels = item['Config']['Labels']
            require(item['Id'] == self.ids[key] and item['State']['Running']
                    and labels['com.docker.compose.project'] == project
                    and labels['com.docker.compose.service'] == service, 'service identity')
        return items

    def paused(self, items):
        return {k for k,v in items.items() if v['State']['Paused']}

    def compare(self, deadline, frozen):
        items = self.inspect()
        require(self.paused(items) == (set(self.writers) if frozen else set()), 'unexpected pause')
        samples, volumes = [], set()
        for project, api, db in zip(self.projects, ('api','new_api'), ('postgres','new_db')):
            for key, name, dest in [(db,'pgdata','/var/lib/postgresql/data'), (api,'static-data','/app/static')]:
                mount, = [m for m in items[key]['Mounts'] if m['Destination'] == dest]
                require(mount['Type']=='volume' and mount['Name']==project+'_'+name
                        and mount['Source'] not in volumes, 'volume identity')
                volumes.add(mount['Source'])
            samples.append(snapshot(self.docker, self.ids[db], Path(mount['Source']), deadline))
        left, right = samples
        require(left[0] == self.schema, 'unexpected schema')
        for i, name in enumerate(('schema','tables','sequences','media')):
            require(left[i] == right[i], name+' mismatch')
        if self.projects == PROJECTS:
            require(len(left[1]) == 8 and len(left[2]) == 6, 'inventory drift')
        require(time.monotonic() < deadline, 'comparison timeout')
        return digest(json.dumps(left, sort_keys=True).encode())

    def freeze(self, deadline):
        require(not self.paused(self.inspect()), 'already paused')
        for key in self.writers:
            self.docker('pause', self.ids[key])
        self.baseline = self.compare(deadline, True)
        self.verify(deadline)

    def verify(self, deadline):
        require(self.baseline and self.compare(deadline, True) == self.baseline, 'unstable snapshot')

    def resume(self):
        # A failed candidate must not prevent recovery of the original API.
        for key in self.writers:
            paused = self.paused(self.inspect([key]))
            if key in paused:
                self.docker('unpause', self.ids[key])
        require(not self.paused(self.inspect(self.writers)), 'resume failed')
        # Docker can reset health to starting after unpause. Wait for the next
        # successful check before sending users back to the legacy API.
        until = time.monotonic()+30
        while True:
            state = self.inspect(['api'])['api']['State']
            if 'Health' not in state or state['Health']['Status']=='healthy':
                return
            require(time.monotonic()<until, 'legacy API did not recover')
            time.sleep(.5)
