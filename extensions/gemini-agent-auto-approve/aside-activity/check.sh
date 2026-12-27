#!/bin/bash
set -eu
umask 077
export PATH="$HOME/.nvm/versions/node/v22.22.0/bin:$HOME/.local/bin:/opt/homebrew/bin:/usr/bin:/bin"
cd "$HOME/.local/state/gemini-agent"
node --input-type=module - "$@" <<'NODE'
import fs from 'node:fs';
import {execFileSync as run} from 'node:child_process';
const base=JSON.parse(fs.readFileSync('config.json','utf8'));
const code=fs.readFileSync(process.env.HOME+'/.claude/skills/gemini-agent/scripts/activity.js','utf8');
const runAside=(args)=>{for(let i=0;;i++){try{return run('aside',args,{encoding:'utf8',timeout:150000,maxBuffer:500000,stdio:['ignore','pipe','pipe']});}catch(e){if(i>0||e?.code!=='ETIMEDOUT')throw e;}}};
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
 let r={agent:agent.alias,active:null,action:'unverified'};
 try{
  const before=focus();
  const marker=agent.alias+'-REFILL-'+slot;
  const last=fs.existsSync(agent.alias+'.sent')?Number(fs.readFileSync(agent.alias+'.sent','utf8')):0;
  const fill=process.argv.includes('--fill')&&!agent.observe_only&&now-last>=600000;
  const lastCliHour=fs.existsSync(agent.alias+'.cli-hb')?Number(fs.readFileSync(agent.alias+'.cli-hb','utf8')):0;
  const wantCli=!agent.observe_only&&hourSlot>lastCliHour;
  const tag=cliTag(agent.alias,now);
  const cliProbe=wantCli?{tag,prompt:cliPrompt(tag)}:null;
  const cfg={...agent,marker,fill,cliProbe,approve:!process.argv.includes('--no-approve'),approveDryRun:!process.argv.includes('--approve-click'),until:agent.until||base.until,instructions:agent.instructions+' '+base.scope};
  const output=runAside(['repl','--account',agent.account||base.account,'--profile',agent.profile||base.profile,'var cfg='+JSON.stringify(cfg)+';'+code]);
  const row=output.split('ACTIVITY_RECEIPT ').at(-1).split('\n')[0];
  r=JSON.parse(row);
  if(r.agent!==agent.alias)throw Error();
  if(['sent','uncertain','unsent'].includes(r.action))fs.writeFileSync(agent.alias+'.sent',String(Date.now()));
  if(['sent','already sent','uncertain'].includes(r.cliProbeAction)){fs.writeFileSync(agent.alias+'.cli-hb',String(hourSlot));r.cliProbeVerified=false;}
  const after=before?focus():null;
  if(before&&after){if(before!==after||!r.focusPreserved)r.focusPreserved=false;}else{r.osFocus='unavailable';}
 }catch(e){r.action='unverified';r.err=String(e?.message||e).replace(/\s+/g,' ').slice(0,160);}
 const line=JSON.stringify({time:new Date().toISOString(),...r});
 console.log(line);fs.appendFileSync('receipts.jsonl',line+'\n');
 if(r.focusPreserved===false)break;
}
NODE
