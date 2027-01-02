#!/bin/bash
set -eu
umask 077
export PATH="$HOME/.nvm/versions/node/v22.22.0/bin:$HOME/.local/bin:/opt/homebrew/bin:/usr/bin:/bin"
cd "$HOME/.local/state/gemini-agent"
# The marker requests pause. The CLI can acknowledge it only after the last
# admitted click drains, including hourly probes that run without --fill.
python3 -c '
import fcntl, os, pathlib, re, stat, sys, urllib.parse
idle="--idle-claim" in sys.argv
if idle:
    if len(sys.argv)!=4 or sys.argv[1]!="--idle-claim" or sys.argv[2] not in ("--only=G1","--only=G2","--only=G3") or sys.argv[3]!="--fill":
        raise SystemExit("invalid one-shot idle claim arguments")
    gate=os.environ.get("MAIRON_IDLE_GATE", "")
    instructions=os.environ.get("MAIRON_IDLE_INSTRUCTIONS", "")
    try:
        fd=int(os.environ.get("MAIRON_SENDER_FD", ""))
        parsed=urllib.parse.urlsplit(gate)
        st=os.fstat(fd)
        lock=pathlib.Path.home()/".local/state/mairon-orch/sender.lock"
        dst=lock.stat()
        settings=pathlib.Path.home()/".local/state/mairon-orch/idle-settings.last-good.json"
        import json
        if lock.is_symlink() or settings.is_symlink() or not settings.is_file():
            raise ValueError("idle state path is unsafe")
        mode=json.loads(settings.read_text())
        if not stat.S_ISREG(st.st_mode) or (st.st_dev,st.st_ino)!=(dst.st_dev,dst.st_ino) or fcntl.fcntl(fd,fcntl.F_GETFD)&1:
            raise ValueError("sender lock descriptor is not inherited")
        fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
        if parsed.scheme!="http" or parsed.hostname!="127.0.0.1" or not parsed.port or not re.fullmatch(r"/[A-Za-z0-9_-]{16,}",parsed.path) or parsed.query or parsed.fragment:
            raise ValueError("invalid local admission gate")
        if mode.get("producer")!="automatic" or type(mode.get("generation")) is not int or not instructions.strip():
            raise ValueError("idle producer is not admitted")
        if not instructions.startswith("[REFILL-LIVE ") or instructions.count("[REFILL-LIVE ")!=1:
            raise ValueError("missing one live claim marker")
    except Exception as e:
        raise SystemExit("idle claim preflight failed: "+str(e))
    os.set_inheritable(fd, True)
elif "--observe-only" not in sys.argv and "--print-cli-probe" not in sys.argv:
    os.makedirs("../mairon-orch", mode=0o700, exist_ok=True)
    fd=os.open("../mairon-orch/sender.lock",os.O_RDWR|os.O_CREAT,0o600)
    fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
    os.set_inheritable(fd,True)
os.execvp("node",["node","--input-type=module","-",*sys.argv[1:]])
' "$@" <<'NODE'
import fs from 'node:fs';
import crypto from 'node:crypto';
import http from 'node:http';
import {promisify} from 'node:util';
import {execFile,execFileSync as run} from 'node:child_process';
const base=JSON.parse(fs.readFileSync('config.json','utf8'));
const idleClaim=process.argv.includes('--idle-claim');
const idleOnly=(process.argv.find(a=>a.startsWith('--only='))||'').slice(7);
const idleInstructions=process.env.MAIRON_IDLE_INSTRUCTIONS;
const idleGate=process.env.MAIRON_IDLE_GATE;
let idleMode=null;
try{idleMode=JSON.parse(fs.readFileSync('../mairon-orch/idle-settings.last-good.json','utf8'));}catch{}
const automaticIdleManaged=idleMode?.producer==='automatic';
if(idleClaim&&(idleMode?.producer!=='automatic'||!Number.isSafeInteger(idleMode?.generation)||!idleInstructions||!idleGate))throw Error('idle claim admission changed');
const code=fs.readFileSync(idleClaim?process.env.MAIRON_ACTIVITY_SCRIPT:process.env.HOME+'/.claude/skills/gemini-agent/scripts/activity.js','utf8');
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
 const selectedIdle=idleClaim&&agent.alias===idleOnly;
 let cfg={};
 let r={agent:agent.alias,active:null,action:'unverified'};
 try{
  const before=focus();
  const marker=agent.alias+'-REFILL-'+slot;
  const last=fs.existsSync(agent.alias+'.sent')?Number(fs.readFileSync(agent.alias+'.sent','utf8')):0;
  const fill=selectedIdle?!agent.observe_only:!idleClaim&&!automaticIdleManaged&&!process.argv.includes('--observe-only')&&process.argv.includes('--fill')&&!agent.observe_only&&now-last>=600000;
  const lastCliHour=fs.existsSync(agent.alias+'.cli-hb')?Number(fs.readFileSync(agent.alias+'.cli-hb','utf8')):0;
  const wantCli=!idleClaim&&!process.argv.includes('--observe-only')&&!agent.observe_only&&hourSlot>lastCliHour;
  const tag=cliTag(agent.alias,now);
  const cliProbe=wantCli?{tag,prompt:cliPrompt(tag)}:null;
  cfg={...agent,marker,fill,cliProbe,approve:idleClaim?false:!process.argv.includes('--no-approve'),approveDryRun:idleClaim||process.argv.includes('--observe-only')||!process.argv.includes('--approve-click'),idleClaim:!!selectedIdle,idleGeneration:idleMode?.generation,idleGate,instructions:idleClaim?idleInstructions:agent.instructions+' '+base.scope,until:agent.until||base.until};
  const routedAgent=idleClaim?{...agent,instructions:idleInstructions}:agent;
  const staged=idleClaim||agent.instructions.includes('[REFILL-LIVE ');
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
    const route=liveRoute(routedAgent,rows,
      Date.now()/1000,Math.min(base.until,cfg.until,deadline||Infinity));
    if(route&&(!idleClaim||route.claim.seat===idleOnly)){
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
      if(idleClaim){cfg.idleClaim=true;cfg.idleGate=idleGate;cfg.idleGeneration=idleMode.generation;}
     }catch(err){if(err.code!=='EEXIST')throw err;}
    }
   }
  }
  const output=await runAside(['repl','--account',agent.account||base.account,'--profile',agent.profile||base.profile],cfg,code);
  const row=output.split('ACTIVITY_RECEIPT ').at(-1).split('\n')[0];
  r=JSON.parse(row);
  if(r.agent!==agent.alias)throw Error();
  if(['sent','uncertain','unsent'].includes(r.action))fs.writeFileSync(agent.alias+'.sent',String(Date.now()));
  if(['sent','already sent','uncertain'].includes(r.cliProbeAction)){fs.writeFileSync(agent.alias+'.cli-hb',String(hourSlot));r.cliProbeVerified=false;}
  const after=before?focus():null;
  if(before&&after){if(before!==after||!r.focusPreserved)r.focusPreserved=false;}else{r.osFocus='unavailable';}
 }catch(e){r.action='unverified';r.err=e?.code==='ETIMEDOUT'?'ETIMEDOUT':'aside_probe_failed';}
 const line=JSON.stringify({time:new Date().toISOString(),...r});
 console.log(line);fs.appendFileSync('receipts.jsonl',line+'\n');
 if(selectedIdle)console.log('IDLE_CLAIM_RESULT '+JSON.stringify({agent:agent.alias,attempt:cfg.live?cfg.claim.attempt:null,job:cfg.live?cfg.claim.job:null,target:cfg.live?cfg.claim.target:null,windowRevision:cfg.liveRevision||null,generation:idleMode.generation,action:r.action,marker:r.marker||cfg.marker,markerVerified:r.markerVerified===true}));
 if(r.focusPreserved===false)break;
}
NODE
