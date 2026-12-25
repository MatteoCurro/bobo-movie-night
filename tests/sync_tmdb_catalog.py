#!/usr/bin/env python3
import importlib.util, json, tempfile
from pathlib import Path
source=Path(__file__).resolve().parents[1]/'scripts/sync_tmdb_catalog.py'
spec=importlib.util.spec_from_file_location('bobo_tmdb_sync',source)
m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m)
assert m.candidate('movie',{'id':5,'title':'','release_date':'2026-11-20'}, {}, None) is None
assert m.candidate('movie',{'id':5,'title':'Cinéma','poster_path':'/abcde.jpg','release_date':'2026-11-20'}, {}, None)['year']==2026
title_only=m.episode_facts({'episodes':[{'episode_number':1,'name':'Una puntata senza immagine','still_path':None},
                                     {'episode_number':2,'name':'','still_path':None}]})
assert title_only['1']['name']=='Una puntata senza immagine'
assert 'image' not in title_only['1']
assert '2' not in title_only
with tempfile.TemporaryDirectory() as t:
    root=Path(t);(root/'data').mkdir()
    baseline={kind: {'schema':1,'items':[{'tmdb_id':i,'title':kind+str(i),'poster':'https://image.tmdb.org/t/p/w342/test.jpg','overview':'original', **({'seasons':[{'n':1,'episodes':2}]} if kind=='tv' else {})} for i in range(1,102)]} for kind in ('movie','tv')}
    (root/'data/movies.json').write_text(json.dumps(baseline['movie']))
    (root/'data/tv.json').write_text(json.dumps(baseline['tv']))
    responses={'/genre/movie/list':{'genres':[{'id':10,'name':'Avventura'}]},'/genre/tv/list':{'genres':[]}}
    calls=[]
    def fetch(path,params=None):
        calls.append(path)
        if path in responses:return responses[path]
        if path=='/trending/movie/week':return {'results':[{'id':102,'title':'New movie','release_date':'2026-11-20','poster_path':'/abcde.jpg','overview':'New','genre_ids':[10]},{'id':2,'title':'New description','poster_path':'/abcde.jpg'}]}
        if path=='/trending/tv/week':return {'results':[{'id':103,'name':'New series','first_air_date':'2026-01-01','poster_path':'/abcde.jpg'}]}
        if path.startswith('/tv/') and '/season/' in path:
            sn=int(path.rsplit('/',1)[-1])
            return {'episodes':[{'episode_number':1,'still_path':None,'name':f'Pilot stagione {sn}'},
                                {'episode_number':2,'still_path':'/abcde.jpg','name':'Secondo episodio'}]}
        if path=='/tv/103':return {'seasons':[{'season_number':1,'episode_count':2},
                                              {'season_number':2,'episode_count':2},
                                              {'season_number':3,'episode_count':2}]}
        if path.endswith('/watch/providers'):return {'results':{'IT':{'flatrate':[{'provider_id':8}]}}}
        return {'results':[]}
    status=m.update(root,fetch)
    assert status['catalog']['movie']['added']==1,status
    assert status['catalog']['tv']['added']==1,status
    assert status['catalog']['movie']['total']==102,status
    movies=json.loads((root/'data/movies.json').read_text())['items']
    assert movies[0]['tmdb_id']==102 and movies[0]['genres']==['Avventura']
    assert next(x for x in movies if x['tmdb_id']==2)['overview']=='original'
    enriched=json.loads((root/'data/enrichment.json').read_text())['items']
    assert enriched['movie:102']['providers_it']['flatrate']==['netflix']
    assert 'episode_images' not in enriched.get('tv:103',{}), 'Shared index must stay small'
    def episode(tid):
        return json.loads((root/'data'/'episodes'/f'{tid}.json').read_text())['episode_images']
    assert episode(103)['seasons']['1']['1']['name']=='Pilot stagione 1'
    assert 'image' not in episode(103)['seasons']['1']['1']
    assert episode(103)['seasons']['3']['2']['image'].startswith('https://image.tmdb.org/')
    assert episode(1)['seasons']['1']['1']['name']=='Pilot stagione 1', 'Historical catalog series must be eligible'
    assert status['episode_series_indexed']>8, 'Backfill must cover many series per run'
    status2=m.update(root,fetch)
    assert episode(103)['seasons']['2']['1']['name']=='Pilot stagione 2', 'Unvisited seasons must eventually be enriched'
    assert episode(103)['seasons']['1']['1']['name']=='Pilot stagione 1', 'Prior seasons must be preserved'
    assert episode(1)['seasons']['1']['1']['name']=='Pilot stagione 1'
    assert status2['catalog']['movie']['added']==0,status2
    assert status2['catalog']['tv']['added']==0,status2
    # Periodic refresh: a previously indexed series receives new episodes
    # and a new season, without removing old episode metadata.
    old=(m.dt.date.today()-m.dt.timedelta(days=14)).isoformat()
    recent=(m.dt.date.today()-m.dt.timedelta(days=13)).isoformat()
    for tid,stamp in ((1,old),(2,recent)):
        path=root/'data'/'episodes'/f'{tid}.json'
        doc=json.loads(path.read_text())
        doc['episode_images']['observed_at']=stamp
        doc['episode_images']['seasons']['1']['1']['image']='https://image.tmdb.org/t/p/w342/oldimg.jpg'
        path.write_text(json.dumps(doc))
    calls.clear()
    def periodic(path,params=None):
        if path=='/tv/1':
            calls.append(path)
            return {'seasons':[{'season_number':1,'episode_count':3},
                               {'season_number':2,'episode_count':1}]}
        if path=='/tv/1/season/1':
            calls.append(path)
            return {'episodes':[{'episode_number':1,'name':'Pilot aggiornato'},
                                {'episode_number':3,'name':'Nuova puntata'}]}
        if path=='/tv/1/season/2':
            calls.append(path)
            return {'episodes':[{'episode_number':1,'name':'Nuova stagione'}]}
        return fetch(path,params)
    m.update(root,periodic)
    tv=json.loads((root/'data/tv.json').read_text())['items']
    assert next(x for x in tv if x['tmdb_id']==1)['seasons']==[{'n':1,'episodes':3},{'n':2,'episodes':1}]
    assert episode(1)['seasons']['1']['3']['name']=='Nuova puntata'
    assert episode(1)['seasons']['2']['1']['name']=='Nuova stagione'
    assert episode(1)['seasons']['1']['1']['image'].endswith('/oldimg.jpg')
    assert episode(1)['seasons']['1']['2']['name']=='Secondo episodio'
    assert episode(1)['observed_at']==m.DATE
    assert '/tv/2' not in calls and '/tv/2/season/1' not in calls
    calls.clear()
    m.update(root,periodic)
    assert '/tv/1' not in calls and '/tv/1/season/1' not in calls
    # A bad detail response cannot erase either seasons or the retry state.
    path=root/'data'/'episodes'/'1.json'
    doc=json.loads(path.read_text())
    doc['episode_images']['observed_at']=old
    path.write_text(json.dumps(doc))
    snapshot=path.read_bytes()
    def unavailable(path,params=None):
        if path=='/tv/1':return {'seasons':[]}
        return periodic(path,params)
    m.update(root,unavailable)
    assert path.read_bytes()==snapshot
    assert next(x for x in json.loads((root/'data/tv.json').read_text())['items'] if x['tmdb_id']==1)['seasons']==[{'n':1,'episodes':3},{'n':2,'episodes':1}]
    # Total source outage must not replace the retained catalog.
    snapshot=(root/'data/movies.json').read_bytes()
    def bad(path,params=None):
        if path.startswith('/genre/'):return {'genres':[]}
        raise ValueError('outage')
    try:m.update(root,bad)
    except RuntimeError:pass
    else:raise AssertionError('Outage must fail loudly')
    assert (root/'data/movies.json').read_bytes()==snapshot
    assert episode(103)['seasons']['1']['1']['name']=='Pilot stagione 1', 'API outage must preserve episode data'
print('TMDB incremental catalog: historical episode backfill, per-title indexes, continuation and outage tests passed')