"""Restore into new isolated volumes only. Never replace a database."""
from pathlib import Path
import hashlib
import os
from prepare import check, docker, isolated
from setup import authorities


def inventory(rel):
    query = br"""
    SELECT format('SELECT %L, count(*), md5(string_agg(md5(row_to_json(t)::text), %L
                   ORDER BY md5(row_to_json(t)::text))) FROM %I.%I t',
                   schemaname||'.'||tablename, '', schemaname, tablename)
    FROM pg_tables WHERE schemaname NOT IN ('pg_catalog','information_schema')
    ORDER BY schemaname, tablename
    \gexec
    """
    rows = rel.compose('exec','-T','postgres','psql','-XAtq','-U','i2','-d','i2',
                       '-v','ON_ERROR_STOP=1',input=query)
    files = rel.compose('exec','-T','api','sh','-ec',
                        'cd /app/static && find . -type f -exec sha256sum {} + | sort')
    check(rows and 'gallery.png' in files and 'test.png' in files,'missing fixture')
    return hashlib.sha256((rows+'\n'+files).encode()).hexdigest()


def original(rel):
    return (os.readlink(rel.host.link),rel.host.link.lstat().st_ino,rel.host.state())


def main():
    isolated()
    source, target = authorities()
    check(not os.path.lexists(target.host.link) and not target.host.pending.exists(), 'managed target')
    check(target.host.project not in docker('volume','ls','-q'), 'existing target volume')
    check(target.host.project not in docker('ps','-a','--format','{{.Names}}'), 'existing target')
    check(not source.host.backups.exists(),'existing snapshot')
    initial = original(source)
    data = inventory(source)
    writers = ('user','admin','api')
    source.compose('stop',*writers)
    try:
        check(source.compose('ps','--services','--status','running')=='postgres','writers not stopped')
        source.backup()
    finally:
        source.compose('up','-d','--no-build','--pull','never','--wait',*writers)
    backup, = source.host.backups.iterdir()
    print('source resumed, backup verified',flush=True)
    target.compose('up','-d','--no-build','--pull','never','--wait','postgres')
    target.compose('exec','-T','postgres','pg_restore','-U','i2','-d','i2',
                   '--single-transaction','--exit-on-error',input=(backup/'postgres.dump').read_bytes())
    target.compose('run','--rm','--no-deps','--pull','never','-T','api','tar','-C','/app/static','-xzf','-',
                   input=(backup/'static-data.tar.gz').read_bytes())
    target.compose('up','-d','--no-build','--pull','never','--wait','--wait-timeout','200')
    target.live()
    check(original(source)==initial,'source generation changed')
    check(inventory(source)==data==inventory(target),'restore drift')
    check(source.schema()==target.schema()==initial[2]['schema'],'schema drift')
    print('restored database, schema, static files and unchanged source current OK',flush=True)


if __name__ == '__main__':
    main()
