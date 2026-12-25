#!/usr/bin/env python3
"""Bobo's self-owned incremental movie/TV catalog and source-labelled enrichments.

Keeps the existing CasaFlix-seeded catalog for compatibility but NEVER reads
CasaFlix or another project's repository. Uses TMDB via a server-side Actions
secret; absent credentials cannot destroy or silently replace cached data.
"""
from __future__ import annotations
import datetime as dt
import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

BASE = "https://api.themoviedb.org/3"
TOKEN = os.environ.get("TMDB_ACCESS_TOKEN", "").strip()
DATE = dt.date.today().isoformat()
KINDS = ("movie", "tv")
MIN_ITEMS = 100
EPISODE_REFRESH_DAYS = 14
IMG = re.compile(r"^/[a-zA-Z0-9_-]{5,180}\.(?:jpg|jpeg|png|webp)$")
PROVIDERS = {8:"netflix", 119:"prime", 337:"disney", 350:"apple",
             531:"paramount", 29:"skygo", 39:"now",1899:"hbo",
             222:"rai",359:"mediaset",283:"crunchyroll"}

def api(path: str, params: dict | None = None) -> dict:
    query = dict(params or {})
    headers = {"Accept":"application/json", "User-Agent":"BoboMovieNight/2.0 (private-club)"}
    if TOKEN.startswith("eyJ") or TOKEN.startswith("Bearer "):
        headers["Authorization"] = "Bearer " + TOKEN.removeprefix("Bearer ").strip()
    else:
        query["api_key"] = TOKEN
    url = BASE + path + "?" + urllib.parse.urlencode(query)
    request = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(request, timeout=18) as response:
        result = json.load(response)
    if not isinstance(result, dict):
        raise ValueError("Unexpected TMDB response")
    return result

def safe_image(raw: object) -> str:
    return "https://image.tmdb.org/t/p/w342" + raw if isinstance(raw,str) and IMG.fullmatch(raw) else ""

def load_json(path: Path, fallback: dict | None = None) -> dict:
    if not path.exists():
        if fallback is not None:return fallback
        raise ValueError("Missing catalog " + str(path))
    result = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(result,dict):raise ValueError("Invalid file " + str(path))
    return result

def save_json(path: Path, payload: dict) -> None:
    serialized = json.dumps(payload, ensure_ascii=False, separators=(",",":"), sort_keys=True) + "\n"
    path.parent.mkdir(parents=True,exist_ok=True)
    if not path.exists() or path.read_text(encoding="utf-8") != serialized:
        temp=path.with_suffix(path.suffix+".tmp")
        temp.write_text(serialized, encoding="utf-8")
        temp.replace(path)

def candidate(kind: str, source: dict, genres: dict[int,str], extra: dict | None = None) -> dict | None:
    try: tid=int(source.get("id") or 0)
    except (ValueError,TypeError):return None
    if tid<1 or source.get("adult",False):return None
    title=str((source.get("title") if kind=="movie" else source.get("name")) or "").strip()
    if not title:return None
    date=str(source.get("release_date") if kind=="movie" else source.get("first_air_date") or "")
    year=int(date[:4]) if re.match(r"^(19|20)\d{2}-",date) else None
    row={"tmdb_id":tid,"title":title}
    if isinstance(source.get("original_language"),str):
        row["original_language"]=source["original_language"][:8]
    if year:row["year"]=year
    for key,tmdb_key in (("poster","poster_path"),("backdrop","backdrop_path")):
        image=safe_image(source.get(tmdb_key))
        if image:row[key]=image
    overview=str(source.get("overview") or "").strip()
    if overview:row["overview"]=overview[:2200]
    vote=source.get("vote_average")
    if isinstance(vote,(int,float)) and vote>0:row["vote"]=round(float(vote),1)
    names=[genres.get(x) for x in source.get("genre_ids",[]) if isinstance(x,int)]
    names=[x for x in names if x]
    if names:row["genres"]=names
    if kind=="tv" and isinstance(extra,dict):
        seasons=[{"n":int(s["season_number"]),"episodes":int(s["episode_count"])}
                 for s in extra.get("seasons",[]) if isinstance(s,dict)
                 and isinstance(s.get("season_number"),int)
                 and isinstance(s.get("episode_count"),int) and s["episode_count"]>0]
        if seasons:row["seasons"]=seasons
    if kind=="movie" and isinstance(extra,dict):
        runtime=extra.get("runtime")
        if isinstance(runtime,int) and runtime>0:row["runtime"]=runtime
    return row

def provider_facts(payload: dict) -> dict:
    it=(payload.get("results") or {}).get("IT") or {}
    included=[]
    for row in it.get("flatrate",[]) or []:
        provider=PROVIDERS.get(row.get("provider_id"))
        if provider and provider not in included:included.append(provider)
    return {"source":"tmdb-watch-providers","observed_at":DATE,"region":"IT","flatrate":included}

def episode_facts(payload: dict) -> dict:
    result={}
    for row in payload.get("episodes",[]) or []:
        number=row.get("episode_number")
        if not isinstance(number,int) or number<1:continue
        image=safe_image(row.get("still_path"))
        name=str(row.get("name") or "").strip()
        # Episode names remain useful even when TMDB has no specific still.
        if not image and not name:continue
        data={"source":"tmdb","observed_at":DATE}
        if name:data["name"]=name
        if image:data["image"]=image
        result[str(number)]=data
    return result

def episode_file(root:Path, tid:int) -> Path:
    """One small JSON file per series: the watch page never downloads every episode."""
    return root/"data"/"episodes"/(str(tid)+".json")

def season_numbers(raw:list) -> list[int]:
    return sorted({int(x.get("n")) for x in raw
                   if isinstance(x,dict) and isinstance(x.get("n"),int)
                   and isinstance(x.get("episodes"),int) and x["episodes"]>0 and x["n"]>=0})

def due_for_retry(value:str, after_days:int) -> bool:
    try:
        return (dt.date.today()-dt.date.fromisoformat(value)).days>=after_days
    except (TypeError,ValueError):
        return True

def select_episode_series(root:Path, rows:list, facts:dict, touched:set[int], maximum:int) -> list[dict]:
    """Breadth-first backlog plus a reserved portion for unfinished seasons."""
    fresh=[]; partial=[]; stale=[]
    for row in rows:
        if not isinstance(row,dict):continue
        try:tid=int(row.get("tmdb_id") or 0)
        except (TypeError,ValueError):continue
        if tid<1:continue
        path=episode_file(root,tid)
        if not path.exists():
            fresh.append((tid not in touched,row))
            continue
        state=load_json(path)
        old=state.get("episode_images") or {}
        numbers=season_numbers(row.get("seasons") or [])
        done=old.get("checked_seasons") or {}
        images=old.get("seasons") or {}
        if not numbers:
            if due_for_retry(state.get("last_attempt"),EPISODE_REFRESH_DAYS):partial.append((tid not in touched,row))
        elif any(str(n) not in done and str(n) not in images for n in numbers):
            partial.append((tid not in touched,row))
        elif due_for_retry(old.get("observed_at"),EPISODE_REFRESH_DAYS):
            stale.append((tid not in touched,old.get("observed_at") or "",row))
    fresh.sort(key=lambda x:x[0])
    partial.sort(key=lambda x:x[0])
    stale.sort(key=lambda x:(x[0],x[1]))
    # Reserve room for overdue refreshes, while preserving the original
    # breadth-first acquisition and continuation queues.
    reserve=min(len(stale),max(1,maximum//2))
    acquisition=maximum-reserve
    continuation=min(acquisition,max(1,acquisition//4))
    first=fresh[:acquisition-continuation]+partial[:continuation]
    work=[row for _,row in first]
    work.extend(row for _,_,row in stale[:reserve])
    if len(work)<maximum:
        remainder=fresh[acquisition-continuation:]+partial[continuation:]
        work.extend(row for _,row in remainder[:maximum-len(work)])
    if len(work)<maximum:
        work.extend(row for _,_,row in stale[reserve:reserve+maximum-len(work)])
    return work[:maximum]

def update(root:Path, fetch=api, limit:int=120, episode_limit:int=140, season_budget:int=140) -> dict:
    catalog={}; previous={}; counts={}
    for kind,name in (("movie","movies.json"),("tv","tv.json")):
        path=root/"data"/name
        document=load_json(path)
        items=document.get("items")
        if not isinstance(items,list) or len(items)<MIN_ITEMS:
            raise ValueError("Catalog missing or abnormally small: "+name)
        catalog[kind]=document
        previous[kind]={str(x["tmdb_id"]):x for x in items
                        if isinstance(x,dict) and str(x.get("tmdb_id","")).isdigit()}
    enrichment=load_json(root/"data"/"enrichment.json",{"schema":1,"items":{}})
    if enrichment.get("schema")!=1 or not isinstance(enrichment.get("items"),dict):
        raise ValueError("Unsupported enrichment schema")
    if not TOKEN and fetch is api:
        print("::warning::TMDB_READ_ACCESS_TOKEN missing: retained catalogs, NO fresh acquisitions")
        return {"status":"credential_required", "note":"Set GitHub TMDB_READ_ACCESS_TOKEN"}
    genres={}
    for kind in KINDS:
        try:
            g=fetch("/genre/"+kind+"/list",{"language":"it-IT"})
            genres[kind]={x["id"]:x["name"] for x in g.get("genres",[]) if isinstance(x.get("id"),int)}
        except (ValueError,KeyError,urllib.error.URLError) as exc:
            print("::warning::Genre lookup unavailable:",kind,type(exc).__name__)
            genres[kind]={}
    entries=[];seen=set();success=0
    # Prioritize a small, rotating batch of Japanese anime so Bobo's existing
    # catalog grows organically without importing thousands of irrelevant titles.
    anime_page = 1 + (int(DATE[-2:]) % 12)
    for kind in ("tv","movie"):
        for page in (1,anime_page):
            try:
                data=fetch("/discover/"+kind,{
                    "language":"it-IT","page":page,"with_genres":"16",
                    "with_original_language":"ja","sort_by":"popularity.desc",
                    "include_adult":"false","vote_count.gte":"35"})
                if not isinstance(data.get("results"),list):continue
            except (ValueError,urllib.error.URLError,TimeoutError):
                continue
            for value in data["results"]:
                if not isinstance(value,dict):continue
                ident=value.get("id")
                if not isinstance(ident,int) or ident<1 or (kind,ident) in seen:continue
                seen.add((kind,ident));entries.append((kind,ident,value))
                if len([x for x in entries if x[0]==kind])>=28:break
    for kind,path in (("movie","/trending/movie/week"),("tv","/trending/tv/week"),
                      ("movie","/movie/now_playing"),("tv","/tv/on_the_air")):
        for page in (1,2):
            try:
                data=fetch(path,{"language":"it-IT","region":"IT","page":page})
                if not isinstance(data.get("results"),list):raise ValueError("Missing results")
                success+=1
            except (ValueError,urllib.error.URLError,TimeoutError) as exc:
                print("::warning::Catalog source unavailable:",path,type(exc).__name__)
                continue
            for value in data["results"]:
                if not isinstance(value,dict):continue
                ident=value.get("id")
                if not isinstance(ident,int) or ident<1 or (kind,ident) in seen:continue
                seen.add((kind,ident));entries.append((kind,ident,value))
    if success==0:raise RuntimeError("No TMDB discovery endpoint succeeded; retained Bobo catalog")
    added={"movie":[],"tv":[]};changed={"movie":0,"tv":0}; touched=[]
    for kind,tid,value in entries[:limit]:
        ident=str(tid);old=previous[kind].get(ident)
        extra=None
        if kind=="tv" and (old is None or not old.get("seasons")):
            try:extra=fetch("/tv/"+ident,{"language":"it-IT"})
            except (ValueError,urllib.error.URLError,TimeoutError):pass
        row=candidate(kind,value,genres[kind],extra)
        if row is None or (old is None and not row.get("poster")) or (kind=="tv" and old is None and not row.get("seasons")):
            continue
        if old is None:
            added[kind].append(row);previous[kind][ident]=row
        else:
            merged={**old,**row}
            if merged!=old:
                old.update(row);changed[kind]+=1
        touched.append((kind,tid,extra))
    for kind in KINDS:
        if added[kind]:catalog[kind]["items"]=added[kind]+catalog[kind]["items"]
        counts[kind]={"added":len(added[kind]),"changed":changed[kind],"total":len(catalog[kind]["items"])}
    # These optional source adapters update only their own enrichment keys.
    facts=enrichment["items"]
    selected=sorted(touched,key=lambda x:(
        bool(facts.get(x[0]+":"+str(x[1]),{}).get("providers_it")),x[0],x[1]))
    providers_checked=0;episodes_checked=0
    for kind,tid,_ in selected[:24]:
        try:res=fetch("/"+kind+"/"+str(tid)+"/watch/providers")
        except (ValueError,urllib.error.URLError,TimeoutError):continue
        facts.setdefault(kind+":"+str(tid),{})["providers_it"]=provider_facts(res)
        providers_checked+=1
    # Migrate old inline episode indexes once. Keep lightweight provider facts in
    # enrichment.json; episode data lives in data/episodes/<tmdb-id>.json.
    episodes_dir=root/"data"/"episodes"
    episodes_dir.mkdir(parents=True,exist_ok=True)
    for key,record in facts.items():
        if not key.startswith("tv:") or not isinstance(record,dict):continue
        legacy=record.get("episode_images")
        if not isinstance(legacy,dict):continue
        try:tid=int(key[3:])
        except ValueError:continue
        destination=episode_file(root,tid)
        if not destination.exists():
            save_json(destination,{"schema":1,"type":"tv","tmdb_id":tid,
                                   "episode_images":legacy})
        record.pop("episode_images",None)

    touched_tv={tid for kind,tid,_ in touched if kind=="tv"}
    candidates=select_episode_series(root,catalog["tv"]["items"],facts,touched_tv,episode_limit)
    seasons_fetched=0;episodes_checked=0;failed_requests=0
    for row in candidates:
        if seasons_fetched>=season_budget:break
        if failed_requests>=12:
            print("::warning::Too many episode fetch failures; preserving queued series for retry")
            break
        tid=int(row["tmdb_id"])
        filepath=episode_file(root,tid)
        state=load_json(filepath,{"schema":1,"type":"tv","tmdb_id":tid})
        current=state.get("episode_images") or {}
        season_items=row.get("seasons") or []
        numbers=season_numbers(season_items)
        refresh_due=bool(current) and due_for_retry(current.get("observed_at"),EPISODE_REFRESH_DAYS)
        grown=set()
        if not numbers or refresh_due:
            try:
                detail=fetch("/tv/"+str(tid),{"language":"it-IT"})
                fresh_seasons=[{"n":int(x["season_number"]),"episodes":int(x["episode_count"])}
                               for x in detail.get("seasons",[]) if isinstance(x,dict)
                               and isinstance(x.get("season_number"),int)
                               and isinstance(x.get("episode_count"),int) and x["episode_count"]>0]
                # A partial response must not erase known seasons or episode counts.
                previous_counts={x["n"]:x["episodes"] for x in season_items
                                 if isinstance(x,dict) and x.get("n") in numbers}
                combined=dict(previous_counts)
                for x in fresh_seasons:
                    n=x["n"]
                    if x["episodes"]>combined.get(n,0):grown.add(n)
                    combined[n]=max(combined.get(n,0),x["episodes"])
                if refresh_due and not fresh_seasons:
                    raise ValueError("TMDB series response has no usable seasons")
                season_items=[{"n":n,"episodes":count} for n,count in sorted(combined.items())]
                numbers=season_numbers(season_items)
                if numbers:row["seasons"]=season_items
            except (ValueError,KeyError,urllib.error.URLError,TimeoutError) as exc:
                failed_requests+=1
                continue
        if not numbers:
            state["last_attempt"]=DATE
            save_json(filepath,state)
            continue
        images=dict(current.get("seasons") or {})
        checked=dict(current.get("checked_seasons") or {})
        missing=[n for n in numbers if str(n) not in checked and str(n) not in images]
        if refresh_due:
            # New episodes normally arrive in the latest season. Refresh it
            # first, plus a newly grown or not-yet-indexed season if needed.
            chosen=[numbers[-1]]
            others=sorted((grown|set(missing))-{numbers[-1]},reverse=True)
            chosen.extend(others[:1])
        elif missing:
            # First pass obtains a recent season as well as the first one.
            if len(missing)>2 and not images:
                chosen=[missing[0],missing[-1]]
            else:
                chosen=missing[:2]
        else:
            continue
        attempted=False
        latest_ok=False
        for season in chosen:
            if seasons_fetched>=season_budget:break
            seasons_fetched+=1
            try:
                response=fetch(f"/tv/{tid}/season/{season}",{"language":"it-IT"})
                if not isinstance(response.get("episodes"),list):
                    raise ValueError("TMDB season response has no episodes")
            except (ValueError,urllib.error.URLError,TimeoutError) as exc:
                failed_requests+=1
                continue
            found=episode_facts(response)
            if found:
                retained=dict(images.get(str(season),{}))
                for number,record in found.items():
                    retained[number]={**retained.get(number,{}),**record}
                images[str(season)]=retained
            # A season response can have newer episode counts than the
            # series summary. Never decrease a known count.
            highest=max((x["episode_number"] for x in response["episodes"]
                         if isinstance(x,dict) and isinstance(x.get("episode_number"),int)),default=0)
            for x in season_items:
                if x["n"]==season and highest>x["episodes"]:
                    x["episodes"]=highest
            checked[str(season)]=DATE
            attempted=True
            if season==numbers[-1]:latest_ok=True
        if attempted:
            state["episode_images"]={"source":"tmdb",
                                     "observed_at":current.get("observed_at") if refresh_due and not latest_ok else DATE,
                                     "seasons":images,"checked_seasons":checked}
            state["last_attempt"]=DATE
            save_json(filepath,state)
            episodes_checked+=1
        if failed_requests>=12:
            print("::warning::Too many episode fetch failures; preserving queued series for retry")
            break
    indexed_series=sum(1 for p in episodes_dir.glob("*.json")
                       if p.is_file() and (load_json(p).get("episode_images") or {}).get("seasons"))
    for kind,name in (("movie","movies.json"),("tv","tv.json")):
        save_json(root/"data"/name,catalog[kind])
    save_json(root/"data"/"enrichment.json",enrichment)
    status={"schema":1,"source":"TMDB","updated_at":dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat(),
            "catalog":counts,"provider_titles_checked":providers_checked,"episode_titles_checked":episodes_checked,
            "episode_series_indexed":indexed_series,"season_requests":seasons_fetched,
            "episode_backfill_remaining":max(0,len(catalog["tv"]["items"])-indexed_series),
            "discovery_pages_ok":success}
    save_json(root/"data"/"catalog-status.json",status)
    print("Bobo catalog autonomous sync:",json.dumps(status,ensure_ascii=False))
    return status

if __name__=="__main__":
    update(Path("."))