/* Qadam barcode reader (no libraries, works offline). Reads Code 128, EAN-13, EAN-8, UPC-A and Code 39 from a video,
   canvas or ImageBitmap. makeDetector() returns an object with async detect(source) -> [{rawValue, format}]. */
(function(){
const L=['3211','2221','2122','1411','1132','1231','1114','1312','1213','3112'];
const G=L.map(s=>s.split('').reverse().join(''));
const PAR=['LLLLLL','LLGLGG','LLGGLG','LLGGGL','LGLLGG','LGGLLG','LGGGLL','LGLGLG','LGLGGL','LGGLGL'];
const C39={'nnnwwnwnn':'0','wnnwnnnnw':'1','nnwwnnnnw':'2','wnwwnnnnn':'3','nnnwwnnnw':'4','wnnwwnnnn':'5','nnwwwnnnn':'6','nnnwnnwnw':'7','wnnwnnwnn':'8','nnwwnnwnn':'9','wnnnnwnnw':'A','nnwnnwnnw':'B','wnwnnwnnn':'C','nnnnwwnnw':'D','wnnnwwnnn':'E','nnwnwwnnn':'F','nnnnnwwnw':'G','wnnnnwwnn':'H','nnwnnwwnn':'I','nnnnwwwnn':'J','wnnnnnnww':'K','nnwnnnnww':'L','wnwnnnnwn':'M','nnnnwnnww':'N','wnnnwnnwn':'O','nnwnwnnwn':'P','nnnnnnwww':'Q','wnnnnnwwn':'R','nnwnnnwwn':'S','nnnnwnwwn':'T','wwnnnnnnw':'U','nwwnnnnnw':'V','wwwnnnnnn':'W','nwnnwnnnw':'X','wwnnwnnnn':'Y','nwwnwnnnn':'Z','nwnnnnwnw':'-','wwnnnnwnn':'.','nwwnnnwnn':' ','nwnnwnwnn':'*'};
function digit(rs,i,tabs){ // 4 runs -> best digit by pattern; returns [digit,type,err]
  const w=rs.slice(i,i+4),T=w[0]+w[1]+w[2]+w[3];if(T<4)return null;let best=null;
  for(const [t,tab] of tabs)for(let d=0;d<10;d++){let e=0;for(let k=0;k<4;k++){const x=w[k]*7/T-(+tab[d][k]);e+=x*x}if(!best||e<best[2])best=[d,t,e]}
  return best&&best[2]<0.6?best:null}
function ean(r){ // r: run array starting with a bar
  for(let s=0;s+3+16+5+16+3<=r.length;s++){
    if(s%2)continue; // must start on a bar
    const m=(r[s]+r[s+1]+r[s+2])/3;if(Math.abs(r[s]-m)>m*.6||Math.abs(r[s+1]-m)>m*.6||Math.abs(r[s+2]-m)>m*.6)continue;
    // 13 digits
    let ds=[],par='',ok=true,i=s+3;
    for(let k=0;k<6;k++){const d=digit(r,i,[['L',L],['G',G]]);if(!d){ok=false;break}ds.push(d[0]);par+=d[1];i+=4}
    if(ok){const p=PAR.indexOf(par);
      if(p>=0){i+=5;let rd=[];for(let k=0;k<6;k++){const d=digit(r,i,[['R',L]]);if(!d){ok=false;break}rd.push(d[0]);i+=4}
        if(ok){const all=[p].concat(ds,rd),sum=all.slice(0,12).reduce((a,v,k)=>a+v*(k%2?3:1),0);if((10-sum%10)%10===all[12])return all.join('')}}
      else if(par==='LLLLLL'){i+=5;let rd=[];ok=true;for(let k=0;k<6;k++){const d=digit(r,i,[['R',L]]);if(!d){ok=false;break}rd.push(d[0]);i+=4}
        if(ok){const all=[0].concat(ds,rd),sum=all.slice(0,12).reduce((a,v,k)=>a+v*(k%2?3:1),0);if((10-sum%10)%10===all[12])return all.join('').slice(1)}}}
    // EAN-8
    ds=[];ok=true;i=s+3;for(let k=0;k<4;k++){const d=digit(r,i,[['L',L]]);if(!d){ok=false;break}ds.push(d[0]);i+=4}
    if(ok){i+=5;for(let k=0;k<4;k++){const d=digit(r,i,[['R',L]]);if(!d){ok=false;break}ds.push(d[0]);i+=4}
      if(ok){const sum=ds.slice(0,7).reduce((a,v,k)=>a+v*(k%2?1:3),0);if((10-sum%10)%10===ds[7])return ds.join('')}}}
  return null}
function c39(r){
  for(let s=0;s+9<=r.length;s+=2){const chars=[];let i=s,ok=true;
    for(;i+9<=r.length;i+=10){const w=r.slice(i,i+9);const sorted=w.slice().sort((a,b)=>a-b);const th=(sorted[5]+sorted[3])/2;
      const key=w.map(x=>x>th?'w':'n').join('');if(key.split('w').length!==4){ok=false;break}const c=C39[key];if(!c){ok=false;break}chars.push(c);if(c==='*'&&chars.length>1)break;if(chars.length>40)break}
    if(ok&&chars.length>=3&&chars[0]==='*'&&chars[chars.length-1]==='*')return chars.slice(1,-1).join('')}
  return null}
const C128=('212222,222122,222221,121223,121322,131222,122213,122312,132212,221213,221312,231212,112232,122132,122231,113222,123122,123221,223211,221132,221231,213212,223112,312131,311222,321122,321221,312212,322112,322211,212123,212321,232121,111323,131123,131321,112313,132113,132311,211313,231113,231311,112133,112331,132131,113123,113321,133121,313121,211331,231131,213113,213311,213131,311123,311321,331121,312113,312311,332111,314111,221411,431111,111224,111422,121124,121421,141122,141221,112214,112412,122114,122411,142112,142211,241211,221114,413111,241112,134111,111242,121142,121241,114212,124112,124211,411212,421112,421211,212141,214121,412121,111143,111341,131141,114113,114311,411113,411311,113141,114131,311141,411131,211412,211214,211232').split(',').map(s=>s.split('').map(Number)); // data values 0-102, 103 Start A, 104 Start B, 105 Start C (6 elements, 11 modules)
const STOP=[2,3,3,1,1,1,2]; // stop: 7 elements, 13 modules
// bits[i]=1 for a dark pixel -> {first: row starts with a bar, r: run lengths}
function bitsRuns(b){const out=[];let cur=b[0],len=0;for(let i=0;i<b.length;i++){if(b[i]===cur)len++;else{out.push(len);cur=b[i];len=1}}out.push(len);return {first:b[0]===1,r:out}}
// global threshold: midpoint of the darkest and lightest pixel (null for a flat row)
function runsOf(row){let mn=255,mx=0;for(let i=0;i<row.length;i++){const v=row[i];if(v<mn)mn=v;if(v>mx)mx=v}
  if(mx-mn<40)return null;const th=(mn+mx)/2,b=new Uint8Array(row.length);for(let i=0;i<row.length;i++)b[i]=row[i]<th?1:0;return bitsRuns(b)}
// local threshold: a bar is darker than 90% of the mean of its neighbourhood (copes with shadows and uneven light)
function runsLocal(row){const n=row.length,win=Math.max(8,(n/12)|0),pre=new Float64Array(n+1),b=new Uint8Array(n);
  for(let i=0;i<n;i++)pre[i+1]=pre[i]+row[i];
  for(let i=0;i<n;i++){const a=Math.max(0,i-win),c=Math.min(n,i+win+1);b[i]=row[i]<0.9*(pre[c]-pre[a])/(c-a)?1:0}
  return bitsRuns(b)}
// 6 runs at p (one Code 128 symbol, 11 modules): best symbol in tab[lo..hi) and its squared error in module widths
function sym6(r,p,tab,lo,hi){let T=0;for(let k=0;k<6;k++){const x=r[p+k];if(!(x>0))return null;T+=x}
  const u=T/11;let bi=-1,be=1e9;
  for(let v=lo;v<hi;v++){const q=tab[v];let e=0;for(let k=0;k<6;k++){const d=r[p+k]/u-q[k];e+=d*d}if(e<be){be=e;bi=v}}
  return [bi,be]}
// 7 runs at p against the stop pattern q (13 modules): squared error in module widths
function stopErr(r,p,q){let T=0;for(let k=0;k<7;k++){const x=r[p+k];if(!(x>0))return 9;T+=x}
  const u=T/13;let e=0;for(let k=0;k<7;k++){const d=r[p+k]/u-q[k];e+=d*d}return e}
// start value, data values, check value -> text (checks the check symbol, follows Code A/B/C switches)
function c128Text(sv,vals){
  if(vals.length<2)return null;
  let sum=sv;for(let j=0;j<vals.length-1;j++)sum+=vals[j]*(j+1);
  if(sum%103!==vals[vals.length-1])return null;
  let set=sv===103?'A':sv===104?'B':'C',out='';
  for(let j=0;j<vals.length-1;j++){const v=vals[j];
    if(set==='C'){if(v<100)out+=v<10?'0'+v:''+v;else if(v===100)set='B';else if(v===101)set='A'}
    else if(set==='B'){if(v<96)out+=String.fromCharCode(32+v);else if(v===99)set='C';else if(v===101)set='A'}
    else{if(v<64)out+=String.fromCharCode(32+v);else if(v<96)out+=String.fromCharCode(v-64);else if(v===99)set='C';else if(v===100)set='B'}}
  return out}
// Code 128 read left to right: start, data..., check, stop
function c128(r){
  for(let i=0;i+6<=r.length;i+=2){
    const st=sym6(r,i,C128,103,106);if(!st||st[1]>0.9)continue;
    const vals=[];let p=i+6,ok=false;
    while(vals.length<150){
      if(p+7<=r.length&&stopErr(r,p,STOP)<0.8){ok=true;break}
      const s=sym6(r,p,C128,0,103);if(!s||s[1]>0.9)break;
      vals.push(s[0]);p+=6}
    if(ok){const t=c128Text(st[0],vals);if(t)return t}}
  return null}
function fmtEan(t){return {rawValue:t,format:t.length===13?'ean_13':t.length===8?'ean_8':'upc_a'}}
// one row of runs (bars at even positions): read it left to right, then right to left
function decodeOrient(o){
  let r=o.r;if(!o.first)r=[0].concat(r);
  let rev=r.slice().reverse();if(r.length%2===0)rev=[0].concat(rev);
  let t;   // Code 128 first: its start, stop and check symbols make a false read very unlikely. rev holds an upside-down code, read normally.
  if((t=c128(r)))return {rawValue:t,format:'code_128'};
  if((t=c128(rev)))return {rawValue:t,format:'code_128'};
  if((t=ean(r)))return fmtEan(t);
  if((t=c39(r)))return {rawValue:t,format:'code_39'};
  if((t=ean(rev)))return fmtEan(t);
  if((t=c39(rev)))return {rawValue:t,format:'code_39'};
  return null}
function decodeRow(row){const g=runsOf(row);let t=g?decodeOrient(g):null;if(!t)t=decodeOrient(runsLocal(row));return t}
function gray(d,n){const o=new Uint8Array(n);for(let i=0,j=0;i<n;i++,j+=4)o[i]=(d[j]*77+d[j+1]*150+d[j+2]*29)>>8;return o}
const api={
  // ImageData -> {rawValue, format} or null. Rows across the height first, then columns (rotated labels).
  scanImageData(id){const w=id.width,h=id.height,g=gray(id.data,w*h),seen=new Map();
    for(const rot of [0,1]){const W=rot?h:w,H=rot?w:h;
      for(let k=0;k<24;k++){const y=Math.floor(H*(0.04+0.92*((k*7)%24)/24)),row=new Uint8Array(W);
        for(let x=0;x<W;x++)row[x]=rot?g[x*w+y]:g[y*w+x];
        const t=decodeRow(row);if(!t)continue;
        if(t.format==='code_128')return t;
        // EAN and Code 39 can come out of noise by chance (a 1-in-10 check digit), so they count only when two rows agree
        const key=t.format+':'+t.rawValue,rows=seen.get(key)||new Set();
        rows.add(rot*100+k);seen.set(key,rows);
        if(rows.size>=2)return t}}
    return null},
  fromImageData(id){const t=api.scanImageData(id);return t?t.rawValue:null}};
// Reads a video frame, canvas or ImageBitmap with the code above (no library, works offline)
class QDetector{
  constructor(){this.cv=null}
  async detect(src){
    const vid='videoWidth' in src,w0=vid?src.videoWidth:src.width,h0=vid?src.videoHeight:src.height;
    if(!w0||!h0)return[];
    if(!this.cv)this.cv=document.createElement('canvas');
    const big=Math.max(w0,h0);
    for(const cap of big>1280?[1280,2400]:[1280]){ // big photo: a second try at a larger size, so thin bars survive
      const sc=Math.min(1,cap/big),w=Math.max(1,Math.round(w0*sc)),h=Math.max(1,Math.round(h0*sc)),cv=this.cv;
      cv.width=w;cv.height=h;const cx=cv.getContext('2d',{willReadFrequently:true});
      cx.drawImage(src,0,0,w,h);const t=api.scanImageData(cx.getImageData(0,0,w,h));
      if(t)return[t]}
    return[]}}
const FORMATS=['code_128','ean_13','ean_8','upc_a','upc_e','code_39','qr_code'];
window.BarDec=api;window.QDetector=QDetector;
// The browser's BarcodeDetector when it exists (Android Chrome), otherwise QDetector
window.makeDetector=()=>{
  if('BarcodeDetector' in window){try{return new BarcodeDetector({formats:FORMATS})}catch(e){try{return new BarcodeDetector()}catch(e2){}}}
  return new QDetector()};
})();
