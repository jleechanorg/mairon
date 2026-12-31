#!/bin/bash
set -eu
umask 077
export PATH="$HOME/.nvm/versions/node/v22.22.0/bin:$HOME/.local/bin:/opt/homebrew/bin:/usr/bin:/bin"
cd "$HOME/.local/state/gemini-agent"
# The marker requests pause. The CLI can acknowledge it only after the last
# admitted click drains, including hourly probes that run without --fill.
python3 -c '
import fcntl, os, sys
if "--observe-only" not in sys.argv and "--print-cli-probe" not in sys.argv:
    os.makedirs("../mairon-orch", mode=0o700, exist_ok=True)
    fd=os.open("../mairon-orch/sender.lock",os.O_RDWR|os.O_CREAT,0o600)
    fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
    os.ftruncate(fd,0)
    os.pwrite(fd,str(os.getpid()).encode(),0)
    os.set_inheritable(fd,True)
os.execvp("node",["node","--input-type=module","-",*sys.argv[1:]])
' "$@" <<'NODE'
import fs from 'node:fs';
import crypto from 'node:crypto';
import http from 'node:http';
import {promisify} from 'node:util';
import {pathToFileURL} from 'node:url';
import {execFile,execFileSync as run} from 'node:child_process';
const base=JSON.parse(fs.readFileSync('config.json','utf8'));
const scriptsDir=process.env.HOME+'/.claude/skills/gemini-agent/scripts/';
const code=fs.readFileSync(scriptsDir+'activity.js','utf8');
const tabHealthMod=fs.existsSync(scriptsDir+'tab-health.mjs')?await import(pathToFileURL(scriptsDir+'tab-health.mjs').href):null;
const execute=promisify(execFile);
// Aside runs outside this filesystem. Retire the read-only check before retry.
const withPauseCheck=async(settings,invoke)=>{
 if(!settings.fill&&!settings.cliProbe)return invoke(settings);
 const route='/'+crypto.randomUUID();
 const server=http.createServer((req,res)=>{
  res.setHeader('Cache-Control','no-store');
  if(req.method!=='GET'||req.url!==route||req.headers.origin)return res.writeHead(404).end();
  try{res.statusCode=fs.lstatSync('paused',{throwIfNoEntry:false})?409:204;}
  catch{res.statusCode=503;}
  res.end();
 });
 await new Promise((resolve,reject)=>{server.once('error',reject);server.listen(0,'127.0.0.1',resolve);});
 try{return await invoke({...settings,pauseCheck:'http://127.0.0.1:'+server.address().port+route});}
 finally{server.close();server.closeAllConnections();}
};
const runAside=async(args,cfg,code)=>{
 const attempt=settings=>withPauseCheck(settings,async current=>(await execute('aside',
  [...args,'var cfg='+JSON.stringify(current)+';'+code],{encoding:'utf8',timeout:150000,maxBuffer:500000})).stdout);
 try{return await attempt(cfg);}
 catch(e){
  if(e?.code!=='ETIMEDOUT'&&!(e?.killed&&e.signal==='SIGTERM'))throw e;
  // A timed-out command may already have sent a prompt or confirmed a card.
  return attempt({...cfg,fill:false,approveDryRun:true,cliProbe:null,recovery:true});
 }
};
// Jeffrey, Dec 29: LIVE board. Bind the staged transport header to the open claim.
const openClaims=(agent,rows)=>{
 const active=new Map();
 for(const row of rows){
  if(row.finish)active.delete(row.finish);
  else active.set(row.attempt,row);
 }
 return [...active.values()].filter(r=>r.seat===agent.alias);
};
const liveRoute=(agent,rows,now,until)=>{
 const blocks=agent.instructions.split('[REFILL-LIVE ');
 if(blocks.length!==2)return null;
 const claims=openClaims(agent,rows);
 if(claims.length!==1)return null;
 const {attempt,job,target,owner}=claims[0];
 const prefix='attempt='+attempt+' job='+job+' target='+target+' expiry=';
 if(!blocks[1].startsWith(prefix))return null;
 const [expiry,...rest]=blocks[1].slice(prefix.length).split(' ');
 if(!/^\d+$/.test(expiry)||rest[0]!=='owner='+owner+']')return null;
 const end=Math.min(until,Number(expiry));
 return now<end?{marker:agent.alias+'-LIVE-'+attempt,until:end,claim:claims[0]}:null;
};
const focus=()=>{try{const asn=run('lsappinfo',['front'],{encoding:'utf8',timeout:15000,stdio:['ignore','pipe','pipe']}).trim();if(asn){const m=run('lsappinfo',['info','-only','name',asn],{encoding:'utf8',timeout:15000,stdio:['ignore','pipe','pipe']}).match(/"([^"]+)"/);if(m&&m[1])return m[1].trim();}}catch{}try{const v=run('osascript',['-e','tell application "System Events" to get name of first application process whose frontmost is true'],{encoding:'utf8',timeout:10000,stdio:['ignore','pipe','pipe']}).trim();if(v)return v;}catch{}return null;};
const CLI_PROBES='gh auth status; gcloud auth list; bq ls --max_results=1 --project_id=worldarchitecture-ai; gcloud firestore databases list --project=worldarchitecture-ai; gcloud run services list --region=us-central1 --limit=1 --project=worldarchitecture-ai';
const cliTag=(alias,ms)=>'CLI-HB-'+new Date(ms).toISOString().slice(0,13).replace(/[-:]/g,'')+'-'+alias;
const cliPrompt=(tag)=>`From cloud-sat-orch, hourly read-only CLI health check ${tag}. Do NOT use Tailscale. Run read-only checks once each in your environment and reply with ${tag}, exit code, and 1-line summary only (NO secrets/tokens/URLs/edits): ${CLI_PROBES}.`;
if(process.argv.includes('--print-cli-probe')){
 const ms=Date.now();
 for(const agent of base.agents){
  const tag=cliTag(agent.alias,ms);
  console.log(JSON.stringify({agent:agent.alias,tag,prompt:cliPrompt(tag)}));
 }
 process.exit(0);
}
for(const agent of base.agents){
 const now=Date.now(),slot=Math.floor(now/1200000),hourSlot=Math.floor(now/3600000);
 if(now>=base.until*1000||fs.existsSync('paused'))break;
 if(agent.until && now>=agent.until*1000)continue;
 if(process.argv.includes('--g1-only')&&agent.alias!=='G1')continue;
 const only=(process.argv.find(a=>a.startsWith('--only='))||'').slice(7);
 if(only&&agent.alias!==only)continue;
 let r={agent:agent.alias,active:null,action:'unverified'},tabHealth=null;
 try{
  const before=focus();
  const marker=agent.alias+'-REFILL-'+slot;
  const last=fs.existsSync(agent.alias+'.sent')?Number(fs.readFileSync(agent.alias+'.sent','utf8')):0;
  const fill=!process.argv.includes('--observe-only')&&process.argv.includes('--fill')&&!agent.observe_only&&now-last>=600000;
  const lastCliHour=fs.existsSync(agent.alias+'.cli-hb')?Number(fs.readFileSync(agent.alias+'.cli-hb','utf8')):0;
  const wantCli=!process.argv.includes('--observe-only')&&!agent.observe_only&&hourSlot>lastCliHour;
  const tag=cliTag(agent.alias,now);
  const cliProbe=wantCli?{tag,prompt:cliPrompt(tag)}:null;
  const observeOnly=process.argv.includes('--observe-only')||Boolean(agent.observe_only);
  let canonicalUrl=null,isQueryProbe=false,extensionId=null,routeInfo=null;
  if(tabHealthMod){
   try{routeInfo=tabHealthMod.resolveAgentRoute(agent,base);}catch(e){console.error('tab_health_route_error',agent.alias,e?.message||e);}
   canonicalUrl=routeInfo?.canonicalUrl||null;
   isQueryProbe=Boolean(routeInfo?.isQueryProbe);
   const extId=agent.extensionId||base.extensionId||null,extPath=agent.extensionPath||base.extensionPath||null;
   try{extensionId=tabHealthMod.resolveExtensionId({extensionId:extId,extensionPath:extPath,homeDir:process.env.HOME||null});}catch(e){console.error('tab_health_ext_id_error',agent.alias,e?.message||e);}
  }
  const cfg={...agent,marker,fill,cliProbe,observe_only:observeOnly,...(canonicalUrl?{canonicalUrl,isQueryProbe}:{}),...(extensionId?{extensionId}:{}),approve:!process.argv.includes('--no-approve'),approveDryRun:observeOnly||!process.argv.includes('--approve-click'),until:agent.until||base.until,instructions:agent.instructions+' '+base.scope};
  const staged=agent.instructions.includes('[REFILL-LIVE ');
  const windowFile='../mairon-orch/refill-live-window.json';
  const ownerWindow=fs.existsSync(windowFile)?JSON.parse(fs.readFileSync(windowFile,"utf8")):null;
  const deadline=ownerWindow?(Number.isSafeInteger(ownerWindow.until)?ownerWindow.until:Date.parse(ownerWindow.until)/1000):0;
  if(staged||deadline>now/1000){
   cfg.fill=false;
   cfg.boardWindow=true;
   const journalPath="../mairon-orch/refill-live.jsonl";
   const journal=fs.existsSync(journalPath)?fs.readFileSync(journalPath,"utf8"):"";
   if(journal&&!journal.endsWith("\n"))throw Error("incomplete journal");
   const rows=journal?journal.trim().split("\n").map(line=>JSON.parse(line)):[];
   cfg.cliProbe=null; // A seat can become reserved while Aside waits for Activity.
   if(staged&&fill){
    const route=liveRoute(agent,rows,
      Date.now()/1000,Math.min(base.until,cfg.until,deadline||Infinity));
    if(route){
     const window=ownerWindow;
     const anchorPath="../mairon-orch/cloud-sat-anchor.json";
     if(!window||!Number.isSafeInteger(deadline)||deadline<=Date.now()/1000)throw Error("expired fleet window");
     if(fs.existsSync(anchorPath)){
     const anchor=JSON.parse(fs.readFileSync(anchorPath,"utf8"));
     const key=crypto.createHash('sha256').update(JSON.stringify([window.owner,window.revision,deadline])).digest('hex');
     const archive=`../mairon-orch/passes/${key}`;
     if(!fs.existsSync(`${archive}/anchor.json`)||fs.readFileSync(`${archive}/anchor.json`,'utf8')!==fs.readFileSync(anchorPath,'utf8'))throw Error("fleet anchor archive mismatch");
     if(fs.existsSync(`${archive}/cutoff.json`))throw Error("fleet window closed");
     if(fs.existsSync('paused'))throw Error("fleet sender paused");
     if(fs.existsSync(`${archive}/pause.json`)){
      const pause=JSON.parse(fs.readFileSync(`${archive}/pause.json`,"utf8"));
      if(pause.owner!==window.owner||pause.revision!==window.revision||pause.until!==deadline||pause.active!==false)throw Error("fleet pause state invalid");
     }
     const claimPath=`../mairon-orch/passes/${key}/claim-${route.claim.attempt}.json`;
     if(!fs.existsSync(claimPath))throw Error("missing persisted claim");
     const claim=JSON.parse(fs.readFileSync(claimPath,"utf8"));
     if(anchor.owner!==window.owner||anchor.revision!==window.revision||anchor.until!==deadline||claim.owner!==window.owner||claim.revision!==window.revision||claim.until!==deadline||claim.attempt!==route.claim.attempt||claim.job!==route.claim.job||claim.seat!==agent.alias||claim.target!==route.claim.target)throw Error("stale live claim");
     if(anchor.anchor>Date.now()/1000||!anchor.seats.includes(agent.alias))throw Error("seat outside handoff");
     }
     cfg.liveOwner=window.owner;cfg.liveRevision=window.revision;cfg.liveUntil=deadline;
     cfg.window={owner:window.owner,revision:window.revision,until:deadline,claim:route.marker,paused:fs.existsSync('paused')};
     // Reserve before browser submission. Reconcile uncertainty via finish, never auto-replay.
     try{
      fs.writeFileSync(route.marker+'.intent',String(now),{flag:'wx'});
      Object.assign(cfg,route,{fill:true,live:true,cliProbe:null});
     }catch(err){if(err.code!=='EEXIST')throw err;}
    }
   }
  }
  const asideArgs=['repl','--account',agent.account||base.account,'--profile',agent.profile||base.profile];
  if(tabHealthMod&&canonicalUrl&&agent.tabHealth!==false&&!fs.existsSync('paused')){
   const ownedPath='tab-health-owned.json';
   const ownedMap=fs.existsSync(ownedPath)?JSON.parse(fs.readFileSync(ownedPath,'utf8')):{};
   const ownedKey=(agent.profile||base.profile||'')+'|'+canonicalUrl;
   const ownedTargetIds=Array.isArray(ownedMap[ownedKey])?ownedMap[ownedKey]:[];
   const repairCfg={alias:agent.alias,canonicalUrl,email:agent.email||'',extensionId,extensionName:agent.extensionName||base.extensionName||tabHealthMod.DEFAULT_EXTENSION_NAME,badgeSelector:tabHealthMod.BADGE_SELECTOR,ownedTargetIds,observeOnly,paused:fs.existsSync('paused')};
   const repairOut=await runAside(asideArgs,repairCfg,tabHealthMod.buildRepairScript());
   const thParts=repairOut.split('TAB_HEALTH_RECEIPT ');
   if(thParts.length>1){
    try{tabHealth=JSON.parse(thParts.at(-1).split('\n')[0]);}
    catch(e){console.error('tab_health_parse_error',agent.alias,e?.message||e);tabHealth={agent:agent.alias,action:'unverified',reason:'invalid_tab_health_receipt',focusPreserved:null};}
   }else{
    tabHealth={agent:agent.alias,action:'unverified',reason:'missing_tab_health_receipt',focusPreserved:null};
   }
   if(tabHealth.action==='restored'&&tabHealth.sameAccount===true&&typeof tabHealth.targetId==='string'&&tabHealth.targetId.length>0){
    ownedMap[ownedKey]=[...new Set([...ownedTargetIds,tabHealth.targetId])];
    fs.writeFileSync(ownedPath,JSON.stringify(ownedMap,null,2)+'\n');
   }
  }
  if(tabHealth&&tabHealth.focusPreserved!==true){
   r={agent:agent.alias,active:null,action:tabHealth.focusPreserved===false?'focus_lost':(tabHealth.reason||'focus_unknown'),focusPreserved:tabHealth.focusPreserved===false?false:null,tabHealth};
  }else{
   const output=await runAside(['repl','--account',agent.account||base.account,'--profile',agent.profile||base.profile],cfg,code);
   const row=output.split('ACTIVITY_RECEIPT ').at(-1).split('\n')[0];
   r=JSON.parse(row);
   if(r.agent!==agent.alias)throw Error();
   if(tabHealth)r.tabHealth=tabHealth;
  }
  if(['sent','uncertain','unsent'].includes(r.action))fs.writeFileSync(agent.alias+'.sent',String(Date.now()));
  if(['sent','already sent','uncertain'].includes(r.cliProbeAction)){fs.writeFileSync(agent.alias+'.cli-hb',String(hourSlot));r.cliProbeVerified=false;}
  const after=before?focus():null;
  if(tabHealth&&tabHealth.focusPreserved===false)r.focusPreserved=false;
  else if(tabHealth&&tabHealth.focusPreserved===null&&r.focusPreserved!==false)r.focusPreserved=null;
  if(before&&after){if(before!==after||r.focusPreserved===false)r.focusPreserved=false;}else{r.osFocus='unavailable';}
 }catch(e){r.action='unverified';r.err=e?.code==='ETIMEDOUT'?'ETIMEDOUT':'aside_probe_failed';}
 const line=JSON.stringify({time:new Date().toISOString(),...r});
 console.log(line);fs.appendFileSync('receipts.jsonl',line+'\n');
 if(r.focusPreserved===false||(tabHealth&&r.focusPreserved!==true))break;
}
NODE
