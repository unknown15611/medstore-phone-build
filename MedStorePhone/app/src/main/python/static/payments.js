/* MedStore 5.9: Payments.
   JazzCash / EasyPaisa payment request (customer ke phone par PIN, software khud detect karta hai),
   card / bank / online reference, hisaab (hand, accounts, locker, owner), transfers, ledger, CSV, settings.
   Classic script. index.html ke globals istemal karta hai: api, toast, $, esc, fm, form, can, S, B, doPrint,
   afterSave, render, run, todayS, devId. */
(function(){
'use strict';

const WALLET=['jazzcash','easypaisa'];
const REFPM=['card','bank','online'];
const PMN={cash:'Cash',card:'Card machine',jazzcash:'JazzCash',easypaisa:'EasyPaisa',bank:'Bank transfer',online:'Online'};
const BKT={hand:'Hand (cash)',locker:'Security locker',owner:'Owner ke paas',acct_card:'Card machine',acct_jazzcash:'JazzCash',acct_easypaisa:'EasyPaisa',acct_bank:'Bank transfer',acct_online:'Online',acct_other:'Doosra'};
const MOVE_FROM=['hand','locker','acct_card','acct_jazzcash','acct_easypaisa','acct_bank','acct_online','acct_other'];
const FLAG_TXT={
  feat_wallet_request:'JazzCash / EasyPaisa payment request chalu rakhein (default: chalu)',
  feat_manual_ref:'Card / bank / online ka reference darj karna',
  feat_payment_ledger:'Payments ka hisaab (ledger) dikhayein',
  feat_locker:'Security locker aur owner ko transfer',
  ep_sync_approve:'EasyPaisa: request ke jawab par hi approve maanein (sirf sandbox mein verify karke)'};
const STTXT={
  REQUESTED:'Customer ke phone par request gayi. Customer PIN daale to payment khud mil jayegi.',
  TIMEOUT:'Waqt khatam. Agar customer ne payment ki hai to transaction ID daal kar confirm karein, warna dobara bhejein ya cancel karein.',
  APPROVED:'Payment mil gayi.',
  FAILED:'Payment nahi hui.',
  CANCELLED:'Request cancel ho gayi.',
  CONFLICT:'Payment aayi lekin bill nahi bana. Ledger mein refund karein.',
  REVERSED:'Payment wapas (reverse) ho gayi.'};

let CFG=null, CFG_LOADING=false, CFG_NEXT=0;

const n2=v=>Math.round((+v||0)*100)/100;
const gv=(root,id)=>{const el=(root||document).querySelector('#'+id)||document.getElementById(id);return el?String(el.value||'').trim():''};
const pmName=pm=>PMN[pm]||pm;
const flagOn=k=>!!(CFG&&CFG.flags&&CFG.flags[k]);
const chargeOf=p=>n2((+p.paid||0)-Math.min(+p.adv_use||0,+p.paid||0));
const card=(t,v,s)=>`<div style="border:1px solid #d0d7de;border-radius:8px;padding:10px 12px"><div class="muted" style="font-size:13px">${esc(t)}</div><div style="font-size:20px;font-weight:600">Rs ${fm(v)}</div>${s?`<div class="muted" style="font-size:12px">${esc(s)}</div>`:''}</div>`;

/* ---------- config cache ---------- */
async function loadCfg(force){
  if(!S.tok) return CFG;
  if(CFG&&!force) return CFG;
  if(CFG_LOADING||Date.now()<CFG_NEXT) return CFG;
  CFG_LOADING=true;
  try{CFG=await api('/api/pay/config')}
  catch(e){CFG_NEXT=Date.now()+5000}
  finally{CFG_LOADING=false}
  return CFG;
}

/* ---------- sell screen: method ke saath payment ka box (#pr ke neeche) ---------- */
function ensurePanel(){
  const pm=document.getElementById('pm'), pr=document.getElementById('pr');
  if(!pm||!pr||!S.tok) return;
  const old=document.getElementById('pxBox');
  if(!(WALLET.includes(pm.value)||REFPM.includes(pm.value))){if(old)old.remove();return}
  if(old&&old.dataset.pm===pm.value) return;
  if(!CFG){loadCfg(true);return}
  if(old) old.remove();
  const box=document.createElement('div');
  box.id='pxBox';
  box.dataset.pm=pm.value;
  box.style.cssText='margin:6px 0;padding:8px 10px;border:1px dashed #9aa4b2;border-radius:8px;font-size:14px';
  const wal=WALLET.includes(pm.value);
  const modeTxt=CFG.mode==='live'?'LIVE (asal merchant account)':'TEST (simulator: asal request nahi jaegi)';
  let h=`<div class="muted" style="margin-bottom:6px"><b>${esc(pmName(pm.value))}</b> · ${esc(modeTxt)}</div>`;
  if(wal){
    if(!flagOn('feat_wallet_request')){
      h+=`<div class="muted">Payment request band hai (Settings > Payments). Reference box mein likhein.</div>`;
    }else{
      h+=`<div class="row" style="flex-wrap:wrap;gap:6px">
        <input id="pxMob" inputmode="tel" autocomplete="off" placeholder="${esc(pmName(pm.value))} number 03XX XXXXXXX" value="${esc(B.mob||'')}" style="min-width:200px">
        ${pm.value==='jazzcash'?'<input id="pxCnic" inputmode="numeric" maxlength="6" autocomplete="off" placeholder="CNIC aakhri 6 (optional)" style="width:180px">':''}
      </div>
      <label style="display:block;margin-top:6px"><input type="checkbox" id="pxManual"> Manual reference (request nahi bhejni; upar Reference box mein likhein)</label>
      <div class="muted" style="font-size:12px;margin-top:4px">Save dabane par customer ke phone par ${esc(pmName(pm.value))} request jayegi. Payment aate hi bill save ho jayega.</div>`;
    }
  }else{
    h+=`<div class="muted" style="font-size:12px">${esc(pmName(pm.value))} ka reference (RRN / slip number) upar Reference box mein likhein.</div>`;
  }
  if(CFG.pin_set) h+=`<div style="margin-top:6px"><input id="pxPin" type="password" inputmode="numeric" maxlength="8" autocomplete="off" placeholder="Supervisor PIN" style="width:170px"></div>`;
  box.innerHTML=h;
  pr.insertAdjacentElement('afterend',box);
}

/* saveBill ka hook: null = normal save; {ok} = is hook ne bill save/band kar diya */
window.payHook=async function(kind,unpaid,p){
  if(unpaid) return null;
  const pm=p.pay_method||'cash';
  if(pm==='cash') return null;
  await loadCfg(false);
  const charge=chargeOf(p);
  const manual=!!(document.getElementById('pxManual')&&document.getElementById('pxManual').checked);
  const wallet=WALLET.includes(pm)&&flagOn('feat_wallet_request')&&!manual&&charge>0;
  if(!wallet){
    if(CFG&&CFG.pin_set){
      const pin=gv(null,'pxPin');
      if(!pin){toast('Supervisor PIN daalein (manual reference ke liye)',true);return {ok:false}}
      p.pay_pin=pin;
    }
    return null;
  }
  const mob=gv(null,'pxMob')||String(B.mob||'').trim();
  if(!mob){
    toast('Customer ka '+pmName(pm)+' number likhein (ya Manual reference ka tick lagayein)',true);
    return {ok:false};
  }
  return await walletFlow(kind,pm,mob,gv(null,'pxCnic'),p);
};

async function walletFlow(kind,pm,mob,cnic,p){
  const body={provider:pm,mobile:mob,cnic6:cnic,bill:p};
  let row;
  try{row=await api('/api/pay/request',body)}
  catch(e){toast(e.message||'Payment request nahi gayi',true);return {ok:false}}
  return await payOverlay(kind,pm,row,body);
}

/* Request ke baad: status poll, cancel / dobara / manual confirm / simulator */
function payOverlay(kind,pm,row,body){
  return new Promise(resolve=>{
    let cur=row, phase='', timer=null, closed=false;
    const bg=document.createElement('div');
    bg.className='modalbg';
    bg.innerHTML=`<div class="modal" style="max-width:460px">
      <h3 style="margin-top:0">${esc(pmName(pm))} payment</h3>
      <div id="pvAmt" style="font-size:20px;font-weight:600"></div>
      <div class="muted" id="pvMob"></div>
      <p id="pvSt" style="margin:12px 0;font-size:15px"></p>
      <div class="muted" id="pvExp" style="font-size:13px"></div>
      <div class="row" id="pvBtns" style="margin-top:12px;flex-wrap:wrap;gap:8px"></div>
      <div id="pvSec" style="margin-top:12px"></div>
    </div>`;
    document.body.appendChild(bg);
    const q=id=>bg.querySelector('#'+id);
    const qv=id=>{const el=q(id);return el?String(el.value||'').trim():''};

    const finish=res=>{if(closed)return;closed=true;clearTimeout(timer);bg.remove();resolve(res)};
    const onApproved=st=>{
      toast('Payment mil gayi. Bill '+(st.bill_no||'')+' save ho gaya.');
      finish({ok:true});
      S.advI=null;
      if(kind&&st.bill_id) doPrint(st.bill_id,kind);
      afterSave();
    };
    const refresh=async()=>{
      try{cur=await api('/api/pay/status?id='+cur.id)}catch(e){return}
      if(cur.status==='APPROVED'){onApproved(cur);return}
      paint();
    };
    const schedule=ms=>{clearTimeout(timer);timer=setTimeout(poll,ms)};

    const doCancel=async()=>{
      try{cur=await api('/api/pay/cancel',{id:cur.id})}
      catch(e){toast(e.message||'Cancel nahi hua',true);await refresh();return}
      paint();
    };
    const doResend=async()=>{
      try{cur=await api('/api/pay/request',body)}
      catch(e){toast(e.message||'Dobara request nahi gayi',true);return}
      if(cur.status==='APPROVED'){onApproved(cur);return}
      phase='';
      paint();
      schedule(0);
    };
    const doConfirm=async()=>{
      const txn=qv('pvTxn');
      if(txn.length<4){toast('Transaction ID / RRN daalein',true);return}
      try{cur=await api('/api/pay/confirm',{id:cur.id,provider_txn:txn,pay_pin:qv('pvPin')})}
      catch(e){toast(e.message||'Confirm nahi hua',true);await refresh();return}
      if(cur.status==='APPROVED') onApproved(cur); else paint();
    };
    const doSim=async action=>{
      try{cur=await api('/api/pay/sim',{id:cur.id,action})}
      catch(e){toast(e.message||'Simulator masla',true);return}
      if(cur.status==='APPROVED') onApproved(cur); else paint();
    };

    const bindBtns=()=>{
      if(q('pvCancel')) q('pvCancel').onclick=doCancel;
      if(q('pvResend')) q('pvResend').onclick=doResend;
      if(q('pvClose')) q('pvClose').onclick=()=>finish({ok:false});
      if(q('pvConfirm')) q('pvConfirm').onclick=doConfirm;
      if(q('pvSimOk')) q('pvSimOk').onclick=()=>doSim('approve');
      if(q('pvSimNo')) q('pvSimNo').onclick=()=>doSim('fail');
    };
    const paint=()=>{
      q('pvAmt').textContent='Rs '+fm(cur.amount);
      q('pvMob').textContent=(cur.mobile_mask||'')+(cur.mode==='sim'?'  · TEST mode':'');
      let st=STTXT[cur.status]||cur.status;
      if(cur.note&&(cur.status==='FAILED'||cur.status==='CONFLICT')) st+=' ('+cur.note+')';
      q('pvSt').textContent=st;
      const open=cur.status==='REQUESTED'||cur.status==='TIMEOUT';
      q('pvExp').textContent=open&&cur.expires?'PIN ki muddat: '+String(cur.expires).slice(11,16)+' tak':'';
      if(cur.status===phase) return;
      phase=cur.status;
      let btns='';
      if(open) btns+=`<button class="btn" id="pvCancel">Request cancel karein</button>`;
      if(cur.status==='TIMEOUT') btns+=`<button class="btn pri" id="pvResend">Dobara bhejein</button>`;
      if(!open) btns+=`<button class="btn pri" id="pvClose">Band karein</button>`;
      q('pvBtns').innerHTML=btns;
      let sec='';
      if(open){
        sec+=`<div class="fld"><label>Customer ka transaction ID / RRN (manual confirm)</label><input id="pvTxn" autocomplete="off" placeholder="Transaction ID / RRN"></div>`;
        if(CFG&&CFG.pin_set) sec+=`<div class="fld"><label>Supervisor PIN</label><input id="pvPin" type="password" inputmode="numeric" maxlength="8" autocomplete="off"></div>`;
        sec+=`<div class="row"><button class="btn" id="pvConfirm">Confirm karein</button></div>`;
        if(CFG&&CFG.mode==='sim') sec+=`<div class="muted" style="margin-top:10px;font-size:13px">Simulator (sirf test): <button class="btn sm" id="pvSimOk">Customer ne PIN daala</button> <button class="btn sm" id="pvSimNo">Customer ne PIN nahi daala</button></div>`;
      }
      q('pvSec').innerHTML=sec;
      bindBtns();
    };
    const poll=async()=>{
      if(closed) return;
      try{
        const st=await api('/api/pay/status?id='+cur.id);
        cur=st;
        if(st.status==='APPROVED'){onApproved(st);return}
        paint();
        if(st.status==='REQUESTED'||st.status==='TIMEOUT') schedule(1500);
      }catch(e){schedule(2500)}
    };

    if(cur.status==='APPROVED'){onApproved(cur);return}
    paint();
    schedule(1500);
  });
}

setInterval(ensurePanel,700);

/* ---------- Payments view (Reports group) ---------- */
window.vPayments=async function(){
  const main=$('#main');
  if(!main) return;
  main.innerHTML='<div class="muted" style="padding:12px">Payments khul rahe hain…</div>';
  const cfg=await loadCfg(true);
  const f=S.payF||(S.payF={from:todayS(),to:todayS(),q:'',status:'',provider:''});
  const canEdit=can('edit_payment');
  const isAdmin=!!(S.user&&S.user.role==='admin');
  const range='from='+encodeURIComponent(f.from)+'&to='+encodeURIComponent(f.to);
  const ledQs=range+'&q='+encodeURIComponent(f.q)+'&status='+encodeURIComponent(f.status)+'&provider='+encodeURIComponent(f.provider);
  const [sum,led,mv]=await Promise.all([
    api('/api/pay/summary?'+range).catch(e=>({err:e.message||'Hisaab nahi khula'})),
    api('/api/pay/list?'+ledQs).catch(e=>({err:e.message||'Ledger nahi khula'})),
    api('/api/pay/move/list').catch(e=>({err:e.message||'Transfers nahi khuli'}))
  ]);

  const modeBadge=cfg&&cfg.mode==='live'
    ?'<span style="background:#1a7f37;color:#fff;border-radius:10px;padding:2px 9px;font-size:12px">LIVE</span>'
    :'<span style="background:#b26a00;color:#fff;border-radius:10px;padding:2px 9px;font-size:12px">TEST (simulator)</span>';
  let h=`<div class="row" style="flex-wrap:wrap;gap:8px;align-items:center;margin:8px 0">
    <h2 style="margin:0">Payments</h2>${modeBadge}
    ${isAdmin?'<button class="btn sm" id="pyCfg">Settings</button>':''}
    <span class="muted" style="font-size:13px">Asal (live) payments ke liye merchant account chahiye. Pehle Test mode mein sab check karein.</span>
  </div>
  <div class="row" style="flex-wrap:wrap;gap:8px;align-items:end">
    <div class="fld"><label>Se</label><input type="date" id="pyFrom" value="${esc(f.from)}"></div>
    <div class="fld"><label>Tak</label><input type="date" id="pyTo" value="${esc(f.to)}"></div>
    <button class="btn pri" id="pyGo">Dekhein</button>
    <button class="btn sm" id="pyCsvTxn">Ledger CSV</button>
    <button class="btn sm" id="pyCsvSum">Hisaab CSV</button>
    <button class="btn sm" id="pyCsvMv">Transfers CSV</button>
  </div>`;

  if(sum.err){
    h+=`<div class="muted" style="margin:10px 0">Hisaab: ${esc(sum.err)}</div>`;
  }else{
    const bal=k=>{const b=sum.buckets.find(x=>x.key===k);return b?b.balance:0};
    h+=`<div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(170px,1fr));gap:10px;margin:12px 0">
      ${card('Hand (cash) abhi',bal('hand'))}
      ${card('Accounts total abhi',sum.accounts_total)}
      ${card('Security locker abhi',bal('locker'))}
      ${card('Owner ke paas',sum.owner_total,'Owner ne confirm kiya: Rs '+fm(sum.owner_confirmed))}
    </div>`;
    if(sum.conflicts&&sum.conflicts.count){
      h+=`<div style="background:#fdecea;color:#7a1c12;padding:8px 12px;border-radius:6px;margin:8px 0">Dhyan: ${sum.conflicts.count} payment(s) CONFLICT mein hain (Rs ${fm(sum.conflicts.amount)}). Neeche Ledger mein refund confirm karein.</div>`;
    }
    h+=`<div style="overflow-x:auto"><table><tr><th>Bucket</th><th style="text-align:right">Abhi balance</th><th style="text-align:right">Is muddat mein aaya</th><th style="text-align:right">Is muddat mein gaya</th></tr>
      ${sum.buckets.map(b=>`<tr><td>${esc(b.label)}</td><td style="text-align:right">${fm(b.balance)}</td><td style="text-align:right">${fm(b.period_in)}</td><td style="text-align:right">${fm(b.period_out)}</td></tr>`).join('')}
    </table></div>
    <div class="muted" style="font-size:12px;margin-top:4px">Hisaab bills (advance ghataa kar), advance deposits, refunds aur transfers se banta hai.</div>`;
  }

  if(flagOn('feat_locker')&&canEdit){
    h+=`<h3 style="margin-top:18px">Transfer (locker / owner ke paas)</h3>
    <div class="row" style="flex-wrap:wrap;gap:8px;align-items:end">
      <div class="fld"><label>Kahan se</label><select id="mvFrom">${MOVE_FROM.map(k=>`<option value="${k}">${esc(BKT[k])}</option>`).join('')}</select></div>
      <div class="fld"><label>Kahan tak</label><select id="mvTo"><option value="locker">Security locker</option><option value="owner">Owner ke paas</option></select></div>
      <div class="fld"><label>Raqam (Rs)</label><input id="mvAmt" type="number" min="0" step="1"></div>
      <div class="fld"><label>Note</label><input id="mvNote" placeholder="Jaise: shift end"></div>
      <button class="btn pri" id="mvGo">Transfer karein</button>
    </div>`;
  }
  if(!mv.err&&mv.moves){
    h+=`<h3 style="margin-top:14px">Transfers (akhri 300)</h3>
    <div style="overflow-x:auto"><table><tr><th>Waqt</th><th>Kahan se</th><th>Kahan tak</th><th style="text-align:right">Raqam</th><th>Note</th><th>Kisne</th><th>Owner</th></tr>
      ${mv.moves.map(m=>`<tr><td style="white-space:nowrap">${esc(m.created)}</td><td>${esc(BKT[m.from_b]||m.from_b)}</td><td>${esc(BKT[m.to_b]||m.to_b)}</td><td style="text-align:right">${fm(m.amount)}</td><td>${esc(m.note||'')}</td><td>${esc(m.user||'')}</td><td>${m.to_b==='owner'?(m.confirmed?'Confirm: '+esc(m.confirmed_by||''):(isAdmin?`<button class="btn sm" data-own="${m.id}">Owner ne le liya</button>`:'Abhi nahi')):'-'}</td></tr>`).join('')}
    </table></div>`;
  }else if(mv.err){
    h+=`<div class="muted" style="margin-top:12px">Transfers: ${esc(mv.err)}</div>`;
  }

  const STS=[['','Sab'],['APPROVED','APPROVED'],['REQUESTED','REQUESTED'],['TIMEOUT','TIMEOUT'],['FAILED','FAILED'],['CANCELLED','CANCELLED'],['CONFLICT','CONFLICT'],['REVERSED','REVERSED']];
  h+=`<h3 style="margin-top:18px">Payments ka record (ledger)</h3>
  <div class="row" style="flex-wrap:wrap;gap:8px;align-items:end">
    <div class="fld"><label>Search</label><input id="lgQ" value="${esc(f.q)}" placeholder="bill no, ref, mobile, user"></div>
    <div class="fld"><label>Status</label><select id="lgSt">${STS.map(o=>`<option value="${o[0]}" ${o[0]===f.status?'selected':''}>${o[1]}</option>`).join('')}</select></div>
    <div class="fld"><label>Provider</label><select id="lgPv">${[['','Sab'],['jazzcash','JazzCash'],['easypaisa','EasyPaisa']].map(o=>`<option value="${o[0]}" ${o[0]===f.provider?'selected':''}>${o[1]}</option>`).join('')}</select></div>
    <button class="btn" id="lgGo">Filter</button>
  </div>`;
  if(led.err){
    h+=`<div class="muted" style="margin-top:10px">Ledger: ${esc(led.err)}</div>`;
  }else{
    h+=`<div class="muted" style="font-size:13px;margin:6px 0">Approved total: Rs ${fm(led.approved_total)} (${led.count} entries)</div>
    <div style="overflow-x:auto"><table><tr><th>Waqt</th><th>Provider</th><th style="text-align:right">Raqam</th><th>Mobile</th><th>Bill</th><th>Transaction ID</th><th>Status</th><th>Note</th><th></th></tr>
    ${led.rows.map(r=>{
      const canRev=canEdit&&(r.status==='APPROVED'||r.status==='CONFLICT');
      return `<tr><td style="white-space:nowrap">${esc(r.created)}</td><td>${esc(pmName(r.provider))}${r.mode==='sim'?' <span class="muted">(test)</span>':''}</td><td style="text-align:right">${fm(r.amount)}</td><td>${esc(r.mobile_mask||'')}</td><td>${esc(r.bill_no||'')}</td><td>${esc(r.provider_txn||r.gateway_ref||'')}</td><td><b>${esc(r.status)}</b></td><td class="muted" style="font-size:12px;max-width:260px">${esc(r.note||'')}</td><td>${canRev?`<button class="btn sm" data-rev="${r.id}" data-st="${esc(r.status)}">Reverse</button>`:''}</td></tr>`;
    }).join('')}
    </table></div>`;
  }
  main.innerHTML=h;

  const go=()=>{f.from=gv(main,'pyFrom')||f.from;f.to=gv(main,'pyTo')||f.to;render()};
  $('#pyGo').onclick=go;
  $('#lgGo').onclick=()=>{f.q=gv(main,'lgQ');f.status=gv(main,'lgSt');f.provider=gv(main,'lgPv');go()};
  $('#pyCsvTxn').onclick=()=>csvDownload('txn');
  $('#pyCsvSum').onclick=()=>csvDownload('summary');
  $('#pyCsvMv').onclick=()=>csvDownload('moves');
  if($('#pyCfg')) $('#pyCfg').onclick=()=>openSettings(cfg);
  if($('#mvGo')) $('#mvGo').onclick=()=>run(async()=>{
    const amount=+gv(main,'mvAmt');
    if(!(amount>0)){toast('Raqam likhein',true);return}
    await api('/api/pay/move',{from:gv(main,'mvFrom'),to:gv(main,'mvTo'),amount,note:gv(main,'mvNote')});
    toast('Transfer ho gayi');
    render();
  });
  main.querySelectorAll('[data-own]').forEach(b=>b.onclick=()=>run(async()=>{
    await api('/api/pay/move/confirm',{id:+b.dataset.own});
    toast('Owner ka confirm save ho gaya');
    render();
  }));
  main.querySelectorAll('[data-rev]').forEach(b=>b.onclick=()=>reverseFlow(+b.dataset.rev,b.dataset.st));
};

function reverseFlow(id,status){
  const fields=[{k:'reason',label:'Wajah (zaroori)',type:'text',val:''}];
  if(status==='APPROVED'&&can('cancel_bill')) fields.push({k:'cancel_sale',label:'Bill bhi cancel karein (stock wapas; sirf jab bill hi ghalat ho)',type:'bool',val:false});
  form(status==='CONFLICT'?'Refund confirm karein':'Payment reverse karein',fields,async o=>{
    const reason=String(o.reason||'').trim();
    if(!reason) throw {message:'Wajah likhein'};
    await api('/api/pay/reverse',{id,reason,cancel_sale:!!o.cancel_sale});
    toast('Reverse ho gaya');
    render();
  },'Reverse karein');
}

async function csvDownload(what){
  const f=S.payF||{from:'',to:'',q:'',status:'',provider:''};
  const qs='what='+what+'&from='+encodeURIComponent(f.from||'')+'&to='+encodeURIComponent(f.to||'')+
    '&q='+encodeURIComponent(f.q||'')+'&status='+encodeURIComponent(f.status||'')+'&provider='+encodeURIComponent(f.provider||'');
  try{
    const r=await fetch('/api/pay/export?'+qs,{headers:{Authorization:'Bearer '+S.tok,'X-Device':devId()}});
    if(!r.ok){const j=await r.json().catch(()=>({}));throw {message:j.error||'CSV nahi bana'}}
    const blob=await r.blob();
    const a=document.createElement('a');
    a.href=URL.createObjectURL(blob);
    a.download='payments-'+what+'-'+(f.from||'')+'.csv';
    document.body.appendChild(a);
    a.click();
    setTimeout(()=>{URL.revokeObjectURL(a.href);a.remove()},2000);
  }catch(e){toast(e.message||'CSV nahi bana',true)}
}

function openSettings(cfg){
  const jc=cfg.jazzcash||{}, ep=cfg.easypaisa||{}, fl=cfg.flags||{};
  const flagField=k=>({k,label:FLAG_TXT[k],type:'bool',val:!!fl[k]});
  form('Payments settings (sirf admin)',[
    {k:'mode',label:'Mode',type:'select',opts:[['sim','TEST: simulator (default; asal request nahi jaegi)'],['live','LIVE: asal merchant account']],val:cfg.mode||'sim'},
    {k:'timeout',label:'PIN ka intezar (second, 60 se 900)',type:'number',step:1,val:cfg.timeout_sec||180},
    flagField('feat_wallet_request'),flagField('feat_manual_ref'),flagField('feat_payment_ledger'),flagField('feat_locker'),flagField('ep_sync_approve'),
    {k:'jc_env',label:'JazzCash environment',type:'select',opts:[['sandbox','Sandbox (test)'],['live','Live']],val:jc.env||'sandbox'},
    {k:'jc_merchant_id',label:'JazzCash Merchant ID',val:jc.merchant_id||''},
    {k:'jc_password',label:'JazzCash Password '+(jc.password_set?'(set hai; khali = wahi rahe)':'(abhi set nahi)'),type:'password',val:''},
    {k:'jc_salt',label:'JazzCash Integrity Salt '+(jc.salt_set?'(set hai; khali = wahi rahe)':'(abhi set nahi)'),type:'password',val:''},
    {k:'jc_url',label:'JazzCash request URL (khali = default)',val:jc.url||''},
    {k:'jc_inquire_url',label:'JazzCash inquiry URL (khali = default)',val:jc.inquire_url||''},
    {k:'ep_store_id',label:'EasyPaisa Store ID',val:ep.store_id||''},
    {k:'ep_credentials',label:'EasyPaisa credentials '+(ep.credentials_set?'(set hai; khali = wahi rahe)':'(abhi set nahi)'),type:'password',val:''},
    {k:'ep_request_url',label:'EasyPaisa request URL',val:ep.request_url||''},
    {k:'ep_inquire_url',label:'EasyPaisa inquiry URL (khali = koi nahi)',val:ep.inquire_url||''},
    {k:'pin',label:'Supervisor PIN naya (4 se 8 digits; khali = wahi rahe)',type:'password',val:''},
    {k:'clear_pin',label:'Supervisor PIN hata dein'+(cfg.pin_set?'':' (abhi set nahi)'),type:'bool',val:false}
  ],async o=>{
    const pinv=String(o.pin||'').trim();
    if(pinv&&!/^\d{4,8}$/.test(pinv)) throw {message:'PIN 4 se 8 digits ka ho'};
    const t=s=>String(s||'').trim();
    const body={pay_mode:o.mode,pay_timeout_sec:+o.timeout||180,jc_env:o.jc_env,jc_merchant_id:t(o.jc_merchant_id),
      jc_url:t(o.jc_url),jc_inquire_url:t(o.jc_inquire_url),ep_store_id:t(o.ep_store_id),
      ep_request_url:t(o.ep_request_url),ep_inquire_url:t(o.ep_inquire_url),
      flags:{feat_wallet_request:!!o.feat_wallet_request,feat_manual_ref:!!o.feat_manual_ref,
        feat_payment_ledger:!!o.feat_payment_ledger,feat_locker:!!o.feat_locker,ep_sync_approve:!!o.ep_sync_approve}};
    ['jc_password','jc_salt','ep_credentials'].forEach(k=>{if(o[k]) body[k]=o[k]});
    await api('/api/pay/config',body);
    if(pinv) await api('/api/pay/pin',{pin:pinv});
    else if(o.clear_pin) await api('/api/pay/pin',{pin:''});
    CFG=null;
    toast('Payments settings save ho gayi');
    render();
  },'Save');
}

})();
