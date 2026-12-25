const fs=require('node:fs'),vm=require('node:vm'),assert=require('node:assert/strict'),path=require('node:path');
const source=fs.readFileSync(path.resolve(__dirname,'../app/src/main/assets/tv.js'),'utf8');
const range=(start,end)=>source.slice(source.indexOf(start),source.indexOf(end,source.indexOf(start)));
let calls=[], result={seasons:[{n:1,episodes:1}]}, draws=0;
const chosen={type:'tv',tmdb_id:224377,seasons:[{n:1,episodes:1}]};
const ctx={BASE:'https://example.test/',detailPromises:new Map(),status:{chosen,season:1,episode:1,index:new Map(),episodeNames:{}},detailSerial:1,requestVersion:0,
 $:()=>null,image:()=>null,meta:()=>'',drawEpisodes:()=>draws++,window:{},getSeasons:item=>item.seasons,
 fetch:async(url,opts)=>{calls.push({url,opts});return {ok:true,json:async()=>url.includes('/episodes/')?{episode_images:{seasons:{'1':{'2':{name:'Nuovo episodio'}}}}}:{items:{'tv:224377':{type:'tv',tmdb_id:224377,...result}}}};}};
vm.createContext(ctx);
vm.runInContext(range('async function episodeNames(','function seasonControls(')+range('function fetchDetailShard(','async function loadRelated('),ctx);
(async()=>{
 await ctx.loadDetail(chosen,1); await new Promise(setImmediate);
 assert.equal(ctx.status.seasons[0].episodes,1);
 result={seasons:[{n:1,episodes:2}]};
 await ctx.loadDetail(chosen,1); await new Promise(setImmediate);
 assert.equal(ctx.status.seasons[0].episodes,2);
 assert.equal(ctx.status.episodeNames['1']['2'].name,'Nuovo episodio');
 assert.equal(calls.filter(x=>x.url.includes('/tv-detail/')).length,2);
 assert.ok(calls.every(x=>x.opts.cache==='no-cache'));
 const start=calls.length;
 await ctx.fetchDetailShard('0a','movie');await ctx.fetchDetailShard('0a','movie');
 assert.equal(calls.length,start+1);
 console.log('TV episode refresh: updated shard, episode names, and movie cache verified');
})().catch(err=>{console.error(err);process.exitCode=1;});
