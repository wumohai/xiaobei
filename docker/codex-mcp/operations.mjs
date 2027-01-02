import http from 'node:http';
import {z} from 'zod';
import {all, db, hash, identify, now, one, permit, run, tr} from './state.mjs';

const id = z.string().regex(/^[A-Za-z0-9][A-Za-z0-9._:@+-]{0,199}$/);
const uuid = z.string().uuid();
const key = z.string().regex(/^[a-f0-9]{32}$/);
const confirmed = z.literal(true);
const platform = z.enum(['wechat','channels','xhs']);
const article = z.object({
  title:z.string().min(1).max(256), body:z.string().min(1).max(32000),
  media:z.array(id).max(20)
}).strict();
const target = z.object({
  accountId:id, action:z.enum(['draft','publish']), article:article.optional(), versionId:id.optional(),
  scheduledAt:z.number().int().positive().optional(), notify:z.literal(false).optional(),
  visibility:z.enum(['public','private']).optional(),
  options:z.object({
    author:z.string().max(120).optional(), category:z.string().max(100).optional(),
    summary:z.string().max(500).optional(), original:z.boolean().optional(), aiGenerated:z.boolean().optional()
  }).strict().optional()
}).strict().refine(x=>Boolean(x.article)!==Boolean(x.versionId));
const shared = new Set(['devices','revoke','media_login','media_confirm','media_check','media_posts','draft_prepare','draft_submit']);
const writes = new Set(['weixin_save','weixin_remove','revoke','save','upload','submit','cancel','draft_submit']);
const calls = {
  capabilities:{}, devices:{}, revoke:{deviceId:z.string().length(43),confirmed},
  weixin_status:{}, weixin_start:{}, weixin_poll:{ticket:key}, weixin_save:{ticket:key,confirmed},
  weixin_remove:{key,confirmed},
  media_login:{platform,confirmed}, media_confirm:{platform,ticket:uuid},
  media_check:{platform}, media_posts:{platform,limit:z.number().int().min(1).max(50).default(10)},
  accounts:{space:id}, search:{space:id,query:z.string().max(200)}, read:{space:id,version:id},
  save:{space:id,article,previous:id.optional(),confirmed},
  upload_part:{uploadId:uuid,index:z.number().int().min(0).max(159),
    data:z.string().min(4).max(10000).regex(/^[a-zA-Z0-9+/]+={0,2}$/),final:z.boolean()},
  upload:{assetId:uuid,confirmed},
  prepare:{space:id,targets:z.array(target).min(1).max(20)},
  submit:{previewId:uuid,confirmed}, status:{space:id,target:id}, receipts:{space:id},
  cancel:{space:id,target:id,confirmed},
  draft_prepare:{alias:z.string().min(1).max(64),title:z.string().min(1).max(128),
    body:z.string().min(1).max(32000),assetId:uuid},
  draft_submit:{previewId:uuid,confirmed}, history:{}
};
const tickets = new Map();
const inflight = new Set();
// The adapter owns one shared browser. Reject overlap instead of queuing an external action.
let adapterBusy = false;
const duration = 7*86400;
db.exec("CREATE TABLE IF NOT EXISTS operations (actor TEXT,request TEXT,op TEXT,fp TEXT,created INTEGER,state TEXT,response TEXT,PRIMARY KEY(actor,request));"+
        "CREATE INDEX IF NOT EXISTS operations_created ON operations(created);"+
        "UPDATE operations SET state='unknown' WHERE state='running';");
function sweep(){
  for(const [k,v] of tickets) if(v.until<=now())tickets.delete(k);
  run('DELETE FROM operations WHERE created<?',now()-duration);
}
sweep();
setInterval(sweep,60000).unref();

function callSocket(path, op, data){
  return new Promise((resolve,reject)=>{
    const req=http.request({socketPath:path,method:'POST',path:'/'+op,
      headers:{'content-type':'application/json'},signal:AbortSignal.timeout(52000)},async res=>{
      try{
        let body='';
        res.setEncoding('utf8');
        for await(const part of res){
          body+=part;
          if(body.length>2_000_000)throw Error();
        }
        const value=JSON.parse(body);
        if(!value||typeof value!=='object')throw Error();
        if(res.statusCode!==200&&!value.error)throw Error();
        resolve(value);
      }catch{reject(Error())}
    });
    req.on('error',reject);
    req.end(JSON.stringify(data));
  });
}
function output(value){
  const {png,...text}=value;
  const content=[{type:'text',text:JSON.stringify(text)}];
  if(png && !value.error){
    if(typeof png!=='string'||!/^iVBORw0KGgo[A-Za-z0-9+/]*={0,2}$/.test(png))return output({error:'invalid_image'});
    content.push({type:'image',mimeType:'image/png',data:png});
  }
  return {content,isError:Boolean(value.error)};
}
function scope(u,op){
  if(op==='capabilities')return true;
  return u.personal&&(!shared.has(op)||u.media);
}
async function personal(u,op,args,send){
  const action=op.slice(7);
  const owner=hash(u.device+':'+u.version);
  const ticket=tickets.get(owner);
  if(['poll','save'].includes(action) && (!ticket||ticket.id!==args.ticket||ticket.until<=now()))
    return {error:'ticket_expired'};
  const data={user:u.name};
  if(args.ticket)data.ticket=args.ticket;
  if(args.key)data.key=args.key;
  const res=await send('/run/relay/member.sock',action,data);
  if(res.error)return {error:['busy','conflict','expired','invalid','profile'].includes(res.error)?
    res.error:writes.has(op)?'outcome_unknown':'unavailable'};
  if(action==='start'){
    if(typeof res.img!=='string'||!res.img.startsWith('data:image/png;base64,')||!key.safeParse(res.ticket).success)
      return {error:'qr_unavailable'};
    tickets.set(owner,{id:res.ticket,until:now()+235});
    return {ticket:res.ticket,png:res.img.slice(22),state:'awaiting_scan'};
  }
  if(action==='poll'){
    if(res.state==='ready')ticket.until=now()+88;
    return ['wait','scaned','ready'].includes(res.state)?{state:res.state}:{error:'manual_verification_required'};
  }
  if(action==='save')tickets.delete(owner);
  return {items:res.items.map(({key,suffix,linked})=>({key,suffix,linked}))};
}

// The public tool never takes a principal, command, file path, service URL or credential.
async function execute(op,u,a,send,actor){
  if(op==='history')return {operations:all(
    'SELECT request AS requestId,op,created,state FROM operations WHERE actor=? ORDER BY rowid DESC LIMIT 25',actor)};
  if(op==='devices')return {devices:all(
    'SELECT id,name,label,seen,expires,ops,version FROM devices WHERE expires>? ORDER BY seen DESC',now()
  ).map(d=>{
    const current=identify(d);
    return {deviceId:d.id,name:d.name,label:d.label,seen:d.seen,expires:d.expires,
      ops:current?.media?2:current?.personal?1:0,active:!!current,current:d.id===u.device};
  })};
  if(op==='revoke'){
    if(a.deviceId===u.device)return {error:'use_device_page_for_self'};
    return {removed:!!run('DELETE FROM devices WHERE id=?',a.deviceId).changes};
  }
  if(op.startsWith('weixin_'))return personal(u,op,a,send);
  if(op==='capabilities'&&!u.personal)return {personal:false,media:false,reauthorize:true};
  if(adapterBusy)return {error:'busy'};
  const payload={user:u.name,device:hash(u.device),admin:u.media,args:a,sentAt:Date.now()};
  if(Buffer.byteLength(JSON.stringify(payload))>262144)return {error:'request_too_large'};
  adapterBusy=true;
  try{
    const r=await send('/run/xb-ops/ops.sock',op,payload);
    return op==='capabilities'?{...r,personal:u.personal,media:u.media}:r;
  }finally{adapterBusy=false}
}

async function invoke(op,args,getUser,send){
  const u=getUser();
  if(!u)return output({error:'login_required'});
  if(!scope(u,op))return output({error:shared.has(op)?'admin_device_required':'operations_consent_required'});
  const actor=hash(u.version+':'+u.name);
  const writing=writes.has(op);
  const request=args.requestId;
  const fp=writing?hash(JSON.stringify([op,args])):null;
  if(writing){
    const row=one('SELECT fp,state,response FROM operations WHERE actor=? AND request=?',actor,request);
    if(row){
      if(row.fp!==fp)return output({error:'request_id_conflict'});
      if(row.response)return output(JSON.parse(row.response));
      return output({error:row.state==='unknown'?'outcome_unknown':row.state,requestId:request});
    }
  }
  if(inflight.has(u.name)||!permit((op==='upload_part'?'part:':'ops:')+u.name,op==='upload_part'?220:45)||
      (op.endsWith('_login')&&!permit('login:'+u.name,4)))return output({error:'busy'});
  if(writing)run("INSERT INTO operations VALUES(?,?,?,?,?,'running',NULL)",actor,request,op,fp,now());
  inflight.add(u.name);
  try{
    let res;
    try{res=await execute(op,u,args,send,actor)}
    catch{res={error:writing?'outcome_unknown':'service_unavailable'}}
    if(writing){
      const state=res.error==='outcome_unknown'?'unknown':res.error?'failed':'done';
      // Do not store article bodies, account lists, short-lived QR images or binding tickets.
      const receipt={requestId:request,operationState:state};
      for(const field of ['error','state','id','versionId','articleId','batchId','targetId','draft_created','published','mode','removed','account','targets']){
        if(res[field]===undefined)continue;
        receipt[field]=field==='targets'&&Array.isArray(res.targets)?
          res.targets.map(({targetId,accountId,versionId,state})=>({targetId,accountId,versionId,state})):res[field];
      }
      run('UPDATE operations SET state=?,response=? WHERE actor=? AND request=?',state,JSON.stringify(receipt),actor,request);
      res={...res,requestId:request,operationState:state};
    }
    const current=getUser();
    if(!current||current.device!==u.device||current.version!==u.version||!scope(current,op))
      return output({error:'access_changed'});
    return output(res);
  }finally{inflight.delete(u.name)}
}

export function registerOperations(server,getUser,send=callSocket){
  for(const [op,fields] of Object.entries(calls)){
    const writing=writes.has(op);
    const changes=writing||['media_login','media_confirm','weixin_start','weixin_poll','upload_part','prepare','draft_prepare'].includes(op);
    const schema=z.object(writing?{...fields,requestId:uuid}:fields).strict();
    server.registerTool('xiaobei_'+(op==='submit'?'publish_submit':op),{
      description:tr.operations[op]+(writing?tr.writeRule:''),
      inputSchema:schema,
      annotations:{readOnlyHint:!changes,destructiveHint:writing||op==='media_login',idempotentHint:writing||!changes,openWorldHint:true}
    },async args=>{
      try{return await invoke(op,schema.parse(args),getUser,send)}
      catch{return output({error:writing?'outcome_unknown':'operation_failed'})}
    });
  }
}
