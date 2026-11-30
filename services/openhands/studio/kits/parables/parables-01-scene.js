// Parables 01 — flat stick-figure rig drawn on one canvas, deterministic in t.
(function(){
const W=1080,H=1920,D=Math.PI/180,G='#aafb44';
const cv=document.getElementById('c'),ctx=cv.getContext('2d');
const clamp=(x,a=0,b=1)=>Math.min(b,Math.max(a,x));
const lerp=(a,b,u)=>a+(b-a)*u;
const sm=x=>{x=clamp(x);return x*x*(3-2*x)};
const rnd=s=>()=>{s=(s*16807)%2147483647;return (s-1)/2147483646};
const hex=c=>[1,3,5].map(i=>parseInt(c.substr(i,2),16));
const mixc=(a,b,u)=>{const x=hex(a),y=hex(b);return 'rgb('+x.map((v,i)=>Math.round(lerp(v,y[i],clamp(u)))).join(',')+')'};
const up=a=>[Math.sin(a*D),-Math.cos(a*D)];

function line(x1,y1,x2,y2,c,w){ctx.strokeStyle=c;ctx.lineWidth=w;ctx.lineCap='round';ctx.beginPath();ctx.moveTo(x1,y1);ctx.lineTo(x2,y2);ctx.stroke();}
function text(s,x,y,size,w,sp,col,align){ctx.save();ctx.font=`${w||700} ${size}px 'Space Grotesk'`;ctx.letterSpacing=(sp||0)+'px';ctx.textAlign=align||'center';ctx.textBaseline='middle';ctx.fillStyle=col||'#fff';ctx.fillText(s,x+((align||'center')==='center'?(sp||0)/2:0),y);ctx.restore();}
function circ(x,y,r,fill){ctx.fillStyle=fill;ctx.beginPath();ctx.arc(x,y,r,0,7);ctx.fill();}
function rrect(x,y,w,h,r,fill,stroke,lw){ctx.beginPath();ctx.roundRect(x,y,w,h,r);if(fill){ctx.fillStyle=fill;ctx.fill();}if(stroke){ctx.strokeStyle=stroke;ctx.lineWidth=lw||3;ctx.stroke();}}

/* ---------- rig ---------- */
const TORSO=118,NECK=44,UA=72,FA=68,TH=92,SH=92,HR=34;
const BASE={hx:0,hy:0,tor:0,hd:0,k:1,L:[0,0],R:[0,0],A:[0,0],B:[0,0],eA:-1,eB:-1};
function mixP(a,b,u){const o={};for(const k in a){const x=a[k],y=b[k];o[k]=Array.isArray(x)?[lerp(x[0],y[0],u),lerp(x[1],y[1],u)]:lerp(x,y,u);}return o;}
function mk(o){const sc=o.sc||1,p=Object.assign({},BASE,o);delete p.sc;delete p.rA;delete p.rB;
  const k=p.k;if(o.eA===undefined)p.eA=-k;if(o.eB===undefined)p.eB=-k;
  const u=up(p.tor),sh=[p.hx+u[0]*(TORSO-8)*sc,p.hy+u[1]*(TORSO-8)*sc];
  if(o.rA)p.A=[sh[0]+o.rA[0]*sc,sh[1]+o.rA[1]*sc];
  if(o.rB)p.B=[sh[0]+o.rB[0]*sc,sh[1]+o.rB[1]*sc];
  return p;}
function keys(arr){return t=>{if(t<=arr[0][0])return arr[0][1];for(let i=0;i<arr.length-1;i++){if(t<arr[i+1][0])return mixP(arr[i][1],arr[i+1][1],sm((t-arr[i][0])/(arr[i+1][0]-arr[i][0])));}return arr[arr.length-1][1];};}
function ik2(o,f,l1,l2,s){let dx=f[0]-o[0],dy=f[1]-o[1],d=Math.hypot(dx,dy)||1e-3;const dm=Math.min(d,l1+l2-0.5),ux=dx/d,uy=dy/d;
  const al=(l1*l1-l2*l2+dm*dm)/(2*dm),h=Math.sqrt(Math.max(0,l1*l1-al*al));
  return [[o[0]+ux*al+uy*s*h,o[1]+uy*al-ux*s*h],[o[0]+ux*dm,o[1]+uy*dm]];}
function headC(p,sc){const u=up(p.tor),n=up(p.tor+p.hd);const sx=p.hx+u[0]*(TORSO-8)*sc,sy=p.hy+u[1]*(TORSO-8)*sc;return [sx+n[0]*NECK*sc,sy+n[1]*NECK*sc];}
function shoulder(p,sc){const u=up(p.tor);return [p.hx+u[0]*(TORSO-8)*sc,p.hy+u[1]*(TORSO-8)*sc];}
function path(pts,w,c){ctx.strokeStyle=c;ctx.lineWidth=w;ctx.lineCap='round';ctx.lineJoin='round';ctx.beginPath();ctx.moveTo(pts[0][0],pts[0][1]);for(let i=1;i<pts.length;i++)ctx.lineTo(pts[i][0],pts[i][1]);ctx.stroke();}
function fig(p,o){o=o||{};const sc=o.sc||1,col=o.col||'#fff',far=o.far||mixc('#ffffff','#000000',.24),lw=(o.lw||27)*Math.pow(sc,.8);
  const hip=[p.hx,p.hy],sh=shoulder(p,sc),hc=headC(p,sc);
  const leg=(f,c)=>{if(o.noLegs)return;const r=ik2(hip,f,TH*sc,SH*sc,p.k);path([hip,r[0],r[1]],lw,c);};
  const arm=(f,e,c,hurt)=>{const r=ik2(sh,f,UA*sc,FA*sc,e);path([sh,r[0]],lw,c);path([r[0],r[1]],lw,hurt?mixc(c,G,hurt):c);if(hurt>0){ctx.save();ctx.shadowColor=G;ctx.shadowBlur=26*hurt;circ(r[1][0],r[1][1],lw*.62,mixc(c,G,hurt));ctx.restore();}};
  const farc=o.farc||far;
  leg(p.L,farc);arm(p.A,p.eA,farc,o.hurt);
  path([hip,sh],lw*1.15,col);
  leg(p.R,col);arm(p.B,p.eB,col,o.hurt);
  circ(hc[0],hc[1],HR*Math.pow(sc,.9),col);
  if(o.shoes){const y=o.shoes;circ(p.hx-30*sc,y,15,'#fff');circ(p.hx+30*sc,y,15,'#fff');}
}
function standPose(x,gy,sc,k,t,extra){const h=173*sc,b=Math.sin((t||0)*2.1)*2*sc;
  return mk(Object.assign({sc,hx:x,hy:gy-h+b,k,L:[x-15*sc*k,gy],R:[x+15*sc*k,gy],rA:[-24,125],rB:[24,125]},extra||{}));}
function walkPose(t,t0,x0,v,dir,sc,S,gy){S*=sc;const T=2*S/v,hh=173*sc;
  const ph=((t-t0)/T+.25)%1,hx=x0+dir*v*(t-t0);
  const foot=q=>{q=((q%1)+1)%1;if(q<.5)return [S/2-(q/.5)*S,0];const u=(q-.5)/.5;return [-S/2+S*sm(u),-34*sc*Math.sin(Math.PI*u)];};
  const fa=foot(ph),fb=foot(ph+.5),sw=Math.sin(2*Math.PI*ph);
  return mk({sc,hx,hy:gy-hh+Math.abs(Math.sin(2*Math.PI*ph))*-4*sc*-1,k:dir,tor:dir*4,
    L:[hx+dir*fa[0],gy+fa[1]],R:[hx+dir*fb[0],gy+fb[1]],
    rA:[dir*34*sw*-1,118],rB:[dir*34*sw,118]});}

/* ---------- decor ---------- */
function makeRoots(seed,x,y,o){const r=rnd(seed),segs=[];let mx=0;
  function br(px,py,ang,len,lvl,d0,steps){let x2=px+Math.sin(ang)*len,y2=Math.min(y+o.maxD,py+Math.cos(ang)*len);const l=Math.hypot(x2-px,y2-py);
    const s={x:px,y:py,x2,y2,lvl,d0,d1:d0+l};segs.push(s);mx=Math.max(mx,s.d1);if(steps<=0)return;
    br(x2,y2,ang+(r()-.5)*o.jit,len*o.dec*(.85+r()*.3),lvl,s.d1,steps-1);
    if(lvl<o.maxL&&r()<o.bp)br(x2,y2,ang+(r()<.5?-1:1)*(.5+r()*.6),len*.8,lvl+1,s.d1,steps-2);}
  o.angs.forEach(a=>br(x,y,a,o.len,0,0,o.steps));segs.forEach(s=>{s.d0/=mx;s.d1/=mx;});return segs;}
function drawRoots(segs,g,col,w0){ctx.strokeStyle=col;ctx.lineCap='round';segs.forEach(s=>{const f=clamp((g-s.d0)/(s.d1-s.d0));if(f<=0)return;ctx.lineWidth=Math.max(1.3,w0*Math.pow(.62,s.lvl));ctx.beginPath();ctx.moveTo(s.x,s.y);ctx.lineTo(lerp(s.x,s.x2,f),lerp(s.y,s.y2,f));ctx.stroke();});}
const egoRoots=makeRoots(11,210,1000,{angs:[-1.35,-.95,-.45,.45,.95,1.35],len:46,steps:5,dec:.9,jit:.8,bp:.6,maxL:2,maxD:120});
const confRoots=makeRoots(23,830,1000,{angs:[-.55,-.25,0,.25,.55],len:80,steps:8,dec:.96,jit:.8,bp:.8,maxL:3,maxD:600});
function canopy(cx,cy,R,seed,cols){const r=rnd(seed);for(let i=0;i<16;i++){const a=r()*6.28,d=Math.sqrt(r())*R*.62,rr=R*(.3+r()*.22);circ(cx+Math.cos(a)*d,cy+Math.sin(a)*d*.85,rr,cols[i%cols.length]);}}
function trophy(x,y,s,t){ctx.save();ctx.translate(x,y);ctx.scale(s,s);ctx.shadowColor='rgba(255,255,255,.9)';ctx.shadowBlur=30;ctx.fillStyle='#fff';
  ctx.beginPath();ctx.moveTo(-30,-44);ctx.lineTo(30,-44);ctx.quadraticCurveTo(28,2,0,10);ctx.quadraticCurveTo(-28,2,-30,-44);ctx.fill();
  ctx.lineWidth=7;ctx.strokeStyle='#fff';ctx.beginPath();ctx.arc(-32,-30,14,Math.PI*.5,Math.PI*1.5);ctx.stroke();ctx.beginPath();ctx.arc(32,-30,14,-Math.PI*.5,Math.PI*.5);ctx.stroke();
  ctx.fillRect(-5,8,10,22);ctx.fillRect(-24,28,48,12);
  ctx.restore();const a=.5+.5*Math.sin(t*5);ctx.save();ctx.translate(x+22*s,y-50*s);ctx.fillStyle='rgba(255,255,255,'+(.4+.6*a)+')';ctx.beginPath();for(let i=0;i<8;i++){const rr=(i%2?5:22)*(.6+a*.5)*s,an=i*Math.PI/4;ctx.lineTo(Math.cos(an)*rr,Math.sin(an)*rr);}ctx.fill();ctx.restore();}
function groundGlow(y,w,a){ctx.save();ctx.translate(540,y);ctx.scale(1,.07);const g=ctx.createRadialGradient(0,0,0,0,0,w);g.addColorStop(0,'rgba(255,255,255,'+a+')');g.addColorStop(1,'rgba(255,255,255,0)');ctx.fillStyle=g;ctx.beginPath();ctx.arc(0,0,w,0,7);ctx.fill();ctx.restore();}

/* ---------- scene 1: ego & confidence ---------- */
function s1(t){
  const gy=1000;text('EGO',170,170,32,500,7);text('CONFIDENCE',815,170,32,500,7);
  line(40,gy,1040,gy,'#303030',3);
  const storm=sm((t-2.0)/.6)*(1-sm((t-4.7)/.7));
  const fu=clamp((t-3.5)/1.15),fall=-90*Math.pow(fu,2.3)+(fu>=1?Math.sin((t-4.65)*14)*2.5*Math.exp(-(t-4.65)*5):0);
  const wind=Math.sin(t*8)*1.6*storm;
  ctx.save();ctx.translate(210,gy);ctx.rotate((fall+wind)*D);ctx.translate(-210,-gy);
  drawRoots(egoRoots,1,'#5a5a5a',4);
  ctx.fillStyle='#5c5c5c';ctx.fillRect(196,gy-310,28,310);
  canopy(210,560,180,5,['#6a6a6a','#5e5e5e','#767676','#666']);
  ctx.restore();
  if(t>3.0&&t<3.5){const a=t<3.35?1:0;if(a){ctx.save();ctx.shadowColor='#fff';ctx.shadowBlur=26;path([[190,0],[225,150],[185,260],[222,370],[205,470]],7,'#fff');ctx.restore();}
    ctx.fillStyle='rgba(255,255,255,'+(t<3.1?.28:t<3.2?0:t<3.3?.16:0)+')';ctx.fillRect(0,0,W,H);}
  // sapling
  const gr=sm((t-.9)/2.8),sw=Math.sin(t*7+1)*7*storm;
  drawRoots(confRoots,sm((t-.9)/3.2),'#f2f2f2',5);
  if(t<.9){ctx.fillStyle='#444';ctx.beginPath();ctx.ellipse(830,gy,34,9,0,Math.PI,0);ctx.fill();}
  else{ctx.save();ctx.translate(830,gy);ctx.rotate(sw*D);const h=lerp(30,150,gr);line(0,0,0,-h,'#8a8a8a',9);canopy(0,-h-16,lerp(26,62,gr),9,['#8a8a8a','#7a7a7a','#9a9a9a']);ctx.restore();}
  // figures
  const eg=walkPose(t,0,290,90,1,1,70,gy);const egEnd=standPose(506,gy,1,1,t);
  const cover=(x,tt)=>standPose(x,gy,1,1,tt,{rA:[-55,-46],rB:[55,-46],eA:1,eB:-1});
  const egoStand=standPose(506,gy,1,1,t,{rA:[-30,-40],rB:[40,70],tor:3});
  let egoP;
  if(t<2.333)egoP=walkPose(t,0,290,90,1,1,70,gy);else{const u=sm((t-2.4)/.4);const hands=standPose(506,gy,1,1,t,{rA:[-55,-46],rB:[55,-46],eA:1,eB:-1});
    const hands2=standPose(506,gy,1,1,t,{});egoP=mixP(hands2,hands,sm((t-2.45)/.35));if(t>4.7){egoP=mixP(egoP,standPose(506,gy,1,1,t,{rA:[-24,125],rB:[60,40]}),sm((t-4.9)/.5));}}
  fig(egoP,{});
  // confidence
  const cr=mk({hx:700,hy:930,tor:55,hd:-10,k:1,L:[670,gy],R:[715,gy],A:[838,996],B:[838,996]});
  const dig=Math.sin(t*14)*14*(t<1?1:0);
  const crouch=mk({hx:700,hy:930,tor:55,hd:-10,k:1,L:[670,gy],R:[715,gy],A:[838+dig,996-Math.abs(dig)],B:[850+dig,990]});
  const water=mk({hx:700,hy:930,tor:55,hd:-10,k:1,L:[670,gy],R:[715,gy],A:[880,935],B:[905,945]});
  const stand=standPose(760,gy,1,1,t,{rA:[-24,125],rB:[24,125]});
  const stormP=standPose(760,gy,1,1,t,{rA:[-55,-46],rB:[55,-46],eA:1,eB:-1});
  let cp=crouch;if(t>1.0)cp=mixP(crouch,water,sm((t-1.0)/.4));
  if(t>2.3)cp=mixP(cp,stand,sm((t-2.3)/.5));if(t>2.7)cp=mixP(cp,stormP,sm((t-2.7)/.4));if(t>4.8)cp=mixP(cp,stand,sm((t-4.8)/.5));
  fig(cp,{});
  if(t>1.0&&t<2.4){const a=sm((t-1.0)/.4)*(1-sm((t-2.1)/.3));ctx.save();ctx.globalAlpha=a;ctx.translate(cp.B[0],cp.B[1]-4);ctx.rotate(-22*D);rrect(-22,-18,44,34,6,'#8c8c8c');line(-22,-4,-58,8,'#8c8c8c',8);ctx.restore();
    ctx.fillStyle='rgba(235,235,235,'+a+')';for(let i=0;i<4;i++){const q=((t*3+i/4)%1);circ(cp.B[0]-68-q*4,cp.B[1]+4+q*(gy-cp.B[1]-4),3,ctx.fillStyle);}}
  // storm effects
  if(storm>0){ctx.fillStyle='rgba(0,0,0,'+(.38*storm)+')';ctx.fillRect(0,0,W,H);
    ctx.strokeStyle='rgba(220,220,220,'+(.5*storm)+')';ctx.lineWidth=2;const r=rnd(77);for(let i=0;i<70;i++){const x=(r()*1300+t*900)%1300-120,y=((r()*1100+t*1400*(0.8+r()*.4))%1100)+60;line(x,y,x-34,y+90,'rgba(220,220,220,'+(.45*storm)+')',2);}}
}

/* ---------- scene 2: the bar ---------- */
function hangPose(x,t,ph,tr){const hy=676,s=Math.sin(t*1.3+ph);tr=tr||0;const j=Math.sin(t*41)*tr;
  return mk({hx:x+j,hy,tor:1.5*s,k:1,L:[x-12+6*s+j,hy+172],R:[x+14+6*s+j,hy+174],A:[x-17,430],B:[x+17,430],eA:1,eB:-1});}
function s2(t){const gy=940,by=430;
  groundGlow(gy+10,520,.28);
  line(30,by,1050,by,'#bdbdbd',6);
  text('MOTIVATION',210,330,26,500,6);text('DISCIPLINE',540,330,26,500,6);text('OBSESSION',880,330,26,500,6);
  const land=(x,k,u)=>{return standPose(x,gy,1,k,t,{rA:[-24,125],rB:[24,125]});};
  // Motivation x=200
  const mx=200,mh=hangPose(mx,t,0,0);
  const mfall=mk({hx:mx,hy:735,tor:0,k:1,L:[mx-12,880],R:[mx+14,900],rA:[-30,120],rB:[34,118]});
  const mland=mk({hx:mx,hy:800,tor:12,k:1,L:[mx-20,gy],R:[mx+30,gy],rA:[-30,100],rB:[40,95]});
  const msit=mk({hx:mx+10,hy:gy-34,tor:28,hd:30,k:1,L:[mx+110,gy-6],R:[mx+140,gy],A:[mx+110,gy-90],B:[mx+130,gy-78],eA:1,eB:1});
  const mkeys=keys([[0,mh],[1.0,hangPose(mx,1.0,0,0)],[1.2,mfall],[1.45,mland],[2.1,msit],[9,msit]]);
  fig(mkeys(t),{col:mixc('#ffffff','#8c8c8c',sm((t-1.1)/1.0)),far:mixc('#c2c2c2','#6e6e6e',sm((t-1.1)/1.0))});
  // Discipline
  fig(hangPose(540,t,2,0),{});
  // Obsession x=880
  const ox=880,tr=sm((t-1.6)/2.2)*3.2*(t<3.95?1:0);
  const hurt=sm((t-2.0)/1.3);
  const ofall=mk({hx:ox,hy:735,tor:0,k:-1,L:[ox-12,880],R:[ox+14,900],rA:[-30,120],rB:[34,118]});
  const oland=mk({hx:ox,hy:800,tor:-8,k:-1,L:[ox-20,gy],R:[ox+30,gy],rA:[-30,100],rB:[40,95]});
  const ostand=standPose(ox,gy,1,-1,t,{rA:[-36,60],rB:[-52,50],eA:-1,eB:-1});
  let op;
  if(t<3.95)op=hangPose(ox,t,4,tr);
  else if(t<4.15)op=mixP(hangPose(ox,t,4,0),ofall,sm((t-3.95)/.2));
  else if(t<4.4)op=mixP(ofall,oland,sm((t-4.15)/.25));
  else{op=mixP(oland,ostand,sm((t-4.4)/.5));const q=sm((t-4.9)/.2);op.A=[op.A[0]+Math.sin(t*30)*4*q,op.A[1]];}
  fig(op,{hurt});
}

/* ---------- scene 3: one day / day one ---------- */
const SCS=.7,P3=[[150,1500]];for(let k=1;k<=15;k++)P3.push([210+50*(k-1)+25,1500-64*k]);
function s3(t){const gy=1500,sc=SCS;
  line(40,gy,1040,gy,'#2c2c2c',3);
  const one=t<3.45;
  ctx.save();ctx.shadowColor='rgba(255,255,255,.55)';ctx.shadowBlur=14;text(one?'ONE DAY.':'DAY ONE.',540,330,76,700,12);ctx.restore();
  // pole & trophy
  const px=990;rrect(px-6,560,12,gy-560,5,'#8a8a8a');trophy(px,508,1.15,t);
  // stairs
  for(let i=0;i<15;i++){const T=3.9+i*.11,u=sm((t-T)/.16);if(u<=0)continue;const x0=210+50*i,top=gy-64*(i+1),h=(gy-top)*u,c=Math.round(54+i*5);
    ctx.fillStyle=`rgb(${c},${c},${c})`;ctx.fillRect(x0,gy-h,50,h);ctx.fillStyle=`rgb(${c+50},${c+50},${c+50})`;ctx.fillRect(x0,gy-h,50,3);ctx.fillStyle='rgba(0,0,0,.35)';ctx.fillRect(x0+47,gy-h,3,h);}
  const sx=190;
  const lookA=standPose(sx,gy,sc,1,t,{rA:[-24,125],rB:[110,-100],eB:-1,hd:-18});
  const crch=mk({sc,hx:sx,hy:gy-100,tor:10,k:1,L:[sx-14,gy],R:[sx+14,gy],rA:[-10,125],rB:[40,125],hd:20});
  const sit=mk({sc,hx:sx+20,hy:gy-24,tor:6,k:1,L:[sx+95,gy-6],R:[sx+120,gy],rA:[30,100],rB:[60,95],hd:15});
  const lie=mk({sc,hx:260,hy:gy-18,tor:-87,k:1,L:[360,gy-8],R:[385,gy-6],A:[330,gy-18],B:[350,gy-20],eA:1,eB:1});
  const sitUp=mk({sc,hx:260,hy:gy-24,tor:4,k:1,L:[355,gy-8],R:[380,gy-6],rA:[30,100],rB:[60,95],hd:5});
  const stand2=standPose(170,gy,sc,1,t,{rA:[-24,125],rB:[24,125]});
  let p;
  if(t<4.5)p=keys([[0,lookA],[1.0,lookA],[1.4,crch],[1.9,sit],[2.5,lie],[3.0,lie],[3.6,sitUp],[3.95,sitUp],[4.4,stand2]])(t);
  else{const T=.45,t0=4.55,j=Math.floor((t-t0)/T),u=(t-t0)/T-j;
    const st=jj=>{const F=jj%2===0;const rear=P3[jj],front=P3[jj+1];return {rear,front,F};};
    const hipAt=jj=>{const a=P3[jj],b=P3[jj+1];return [(a[0]+b[0])/2+4,(a[1]+b[1])/2-112];};
    const pre=t<t0;const jj=pre?0:j,uu=pre?0:u;
    const s0=st(jj),h0=hipAt(jj),h1=hipAt(jj+1);const e=sm(uu);
    const mv=[lerp(P3[jj][0],P3[jj+2][0],e),lerp(P3[jj][1],P3[jj+2][1],e)-46*Math.sin(Math.PI*uu)];
    let fa=s0.F?mv:P3[jj+1],fb=s0.F?P3[jj+1]:mv;
    // alternate roles: foot A moves on even phases, B on odd
    if(!s0.F){fb=mv;fa=P3[jj+1];}else{fa=mv;fb=P3[jj+1];}
    const hx=lerp(h0[0],h1[0],uu),hy=lerp(h0[1],h1[1],uu)-5*Math.sin(Math.PI*uu);
    const sw=Math.sin(Math.PI*uu)*(s0.F?1:-1);
    p=mk({sc,hx,hy,tor:10,k:1,L:fa,R:fb,rA:[-30*sw-10,120],rB:[30*sw+10,120]});
    if(pre){const w=sm((t-(t0-.4))/.4);const B2=P3[1];const mixTo=mk({sc,hx:lerp(170,h0[0],w),hy:lerp(gy-173*sc,h0[1],w),tor:10*w,k:1,L:[P3[0][0],gy],R:[lerp(185,B2[0],w),lerp(gy,B2[1],w)-40*Math.sin(Math.PI*w)],rA:[-24,125],rB:[24,125]});p=t<t0-.4?stand2:mixTo;}
  }
  fig(p,{sc});
  // daydream
  const b=sm((t-2.35)/.35)*(1-sm((t-3.35)/.2));
  if(b>0){ctx.save();ctx.globalAlpha=b;[[310,1330,7],[340,1285,12],[385,1230,19]].forEach(a=>circ(a[0],a[1],a[2]*b,'#d8d8d8'));
    ctx.beginPath();ctx.ellipse(500,1060,150*b,120*b,0,0,7);ctx.fillStyle='#0c0c0c';ctx.fill();ctx.strokeStyle='#e0e0e0';ctx.lineWidth=5;ctx.stroke();
    trophy(500,1075,1.0*b,t);ctx.restore();}
}

/* ---------- scene 4: procrastinator vs planner ---------- */
const dayAt=t=>{const x=clamp((t-.3)/3.8);return Math.max(1,Math.round(28-27*Math.pow(x,1.25)));};
const tearT={};for(let d=27;d>=1;d--){let lo=0,hi=6;for(let i=0;i<30;i++){const m=(lo+hi)/2;if(dayAt(m)<=d)hi=m;else lo=m;}tearT[d]=hi;}
function page(x,y,n,a,rot,dy){ctx.save();ctx.globalAlpha=a;ctx.translate(x,y+dy);ctx.rotate(rot);rrect(-100,0,200,190,8,'#efefef');
  ctx.fillStyle='#111';ctx.font="700 100px 'Space Grotesk'";ctx.letterSpacing='0px';ctx.textAlign='center';ctx.textBaseline='middle';ctx.fillText(String(n),0,84);
  text(n===1?'DAY LEFT':'DAYS LEFT',0,160,24,700,3,'#111');ctx.restore();}
function cloud(cx,cy,s,col){ctx.fillStyle=col;[[-70,10,52],[-20,-22,66],[40,-6,60],[88,16,44],[10,24,62]].forEach(c=>{ctx.beginPath();ctx.arc(cx+c[0]*s,cy+c[1]*s,c[2]*s,0,7);ctx.fill();});}
function s4(t){const fy=1500,dt=1235,dtop=1250;
  text('PROCRASTINATOR',270,300,28,700,7);text('PLANNER',810,300,28,700,7);
  const d=dayAt(t);
  // window: dot -> day -> night
  const lit=sm((t-1.3)/1.7)*(1-sm((t-3.6)/1.4));
  const bg=Math.round(14+lit*215);rrect(755,400,190,200,4,`rgb(${bg},${bg},${bg})`);
  ctx.fillStyle='#fff';const sunx=790+((t/5.9)*120);if(lit<.2)circ(sunx,440+lit*40,10,'rgba(255,255,255,'+(1-lit*4)+')');
  ctx.strokeStyle='#262626';ctx.lineWidth=9;ctx.strokeRect(755,400,190,200);line(850,400,850,600,'#262626',9);line(755,500,945,500,'#262626',9);
  if(lit>.1){const g=ctx.createRadialGradient(850,720,0,850,720,420);g.addColorStop(0,'rgba(255,255,255,'+(.2*lit)+')');g.addColorStop(1,'rgba(255,255,255,0)');ctx.fillStyle=g;ctx.fillRect(500,400,580,900);}
  // calendar
  const cx=540,cy=360;rrect(cx-104,cy-6,208,200,8,'#6a6a6a');
  page(cx,cy,d,1,0,0);
  [-40,40].forEach(x=>{rrect(cx+x-8,cy-24,16,34,7,'#d8d8d8');rrect(cx+x-3,cy-34,6,22,3,'#111');});
  for(let n=Math.min(27,d+3);n>=Math.max(1,d-0);n--){}
  for(let n=27;n>=1;n--){const a=t-tearT[n];if(a>0&&a<.38){const u=a/.38;page(cx,cy,n+1,1-u,u*.5*(n%2?1:-1),u*u*130);}}
  // cloud
  const cs=lerp(.22,1.55,sm(t/5.2)),ccx=210;cloud(ccx,640+cs*30,cs,'#4d4d4d');cloud(ccx,640+cs*30,cs*.8,'#585858');
  const rainy=t>1.0;if(rainy){const r=rnd(5);for(let i=0;i<22*cs;i++){const x=ccx-90*cs+r()*180*cs,y0=640+cs*90,y=y0+((r()*500+t*620)%(540));if(y<1245)line(x,y,x-5,y+24,'rgba(230,230,230,.7)',3);}}
  if(t>4.6&&(Math.floor(t*6)%3===0)){ctx.save();ctx.shadowColor='#fff';ctx.shadowBlur=22;path([[ccx+20,640+cs*80],[ccx-10,640+cs*130],[ccx+25,640+cs*150],[ccx-5,640+cs*230]],6,'#fff');ctx.restore();}
  // procrastinator
  const px=280,sc=1;const pk=mk({hx:px,hy:dt,tor:14,hd:24,k:1,rA:[38,70],rB:[56,52],eA:-1,eB:-1});
  const scroll=Math.sin(t*9)*5;
  const phone=mk({hx:px,hy:dt,tor:14,hd:24,k:1,rA:[48,64],rB:[62+scroll*.3,48+scroll],eA:-1,eB:-1});
  const panic=mk({hx:px,hy:dt,tor:70,hd:0,k:1,rA:[-18,-66],rB:[-4,-74],eA:1,eB:1});
  const pu=sm((t-4.35)/.4);let pp=mixP(phone,panic,pu);if(pu>0){pp.hx+=Math.sin(t*38)*3*pu;}
  const ph0=headC(pp,1);
  fig(pp,{noLegs:true});
  if(pu<.6){ctx.save();ctx.globalAlpha=1-pu/.6;const hb=[ (pp.A[0]+pp.B[0])/2, (pp.A[1]+pp.B[1])/2 ];ctx.shadowColor='#fff';ctx.shadowBlur=40;ctx.translate(hb[0]+10,hb[1]-10);ctx.rotate(-.35);rrect(-18,-30,36,60,6,'#fff');ctx.shadowBlur=0;ctx.fillStyle='#bbb';for(let i=0;i<4;i++)ctx.fillRect(-12,-24+((i*14+t*60)%52),24,5);ctx.restore();}
  // papers on procrastinator desk
  const np=Math.floor(sm((t-2.8)/1.8)*7);
  // desk (left)
  const desk=(x,w)=>{rrect(x,dtop,w,20,6,'#4a4a4a');ctx.fillStyle='#2a2a2a';ctx.fillRect(x+8,dtop+20,w-16,fy-dtop-20);ctx.fillStyle='#363636';ctx.fillRect(x+8,dtop+20,w-16,4);};
  desk(90,380);
  for(let i=0;i<np;i++){ctx.save();ctx.translate(150+(i%2)*6,dtop-6-i*9);rrect(-34,-8,100,10,2,i%2?'#e6e6e6':'#cfcfcf');ctx.restore();}
  circ(px-30,fy+3,14,'#fff');circ(px+30,fy+3,14,'#fff');
  // planner
  const qx=820;const wk=Math.sin(t*5.5)*7;
  const work=mk({hx:qx,hy:dt,tor:16,hd:30,k:1,rA:[40,112],rB:[70+wk,114],eA:-1,eB:-1});
  const relaxHC=headC(mk({hx:qx,hy:dt,tor:-12,hd:0,k:1}),1);
  const relax=mk({hx:qx,hy:dt,tor:-12,hd:-4,k:1,A:[relaxHC[0]-12,relaxHC[1]+6],B:[relaxHC[0]+14,relaxHC[1]+12],eA:-1,eB:1});
  const ru=sm((t-3.7)/.6);const pl=mixP(work,relax,ru);pl.hy+=Math.sin(t*1.8)*2;
  fig(pl,{noLegs:true});
  desk(640,380);
  rrect(930,dtop-46,46,46,3,'#9a9a9a');rrect(930,dtop-46,46,8,3,'#cfcfcf');
  circ(qx-30,fy+3,14,'#fff');circ(qx+30,fy+3,14,'#fff');
}

/* ---------- scene 5: social battery ---------- */
function battery(x,y,f,mode){const low=f<.3&&mode!=='charge',c=mode==='charge'||low?G:'#fff';
  rrect(x-80,y-36,150,72,12,null,c,6);rrect(x+72,y-14,12,28,3,c);
  for(let i=0;i<4;i++){const fill=clamp(f*4-i);if(fill<=0)continue;rrect(x-70+i*35,y-26,28*fill+0.1,52,5,mode==='charge'?G:(low?G:'#fff'));}
  if(mode==='charge'){ctx.save();ctx.fillStyle='#000';ctx.beginPath();ctx.moveTo(x+4,y-22);ctx.lineTo(x-14,y+4);ctx.lineTo(x-1,y+4);ctx.lineTo(x-6,y+22);ctx.lineTo(x+14,y-6);ctx.lineTo(x+1,y-6);ctx.closePath();ctx.fill();ctx.restore();}}
function s5(t){const gy=1700,sc=1.45;
  const l1='YOUR SOCIAL BATTERY IS LIMITED.',l2='BE MINDFUL OF WHO DRAINS IT',l3='AND WHO CHARGES IT.';
  const ty=(s,a,b)=>s.slice(0,Math.floor(s.length*clamp((t-a)/(b-a))));
  ctx.save();ctx.globalAlpha=sm((t-.2)/.5);text(l1,540,300,36,700,6,'#fff');ctx.restore();
  text(ty(l2,2.3,3.7),540,352,36,700,6);text(ty(l3,3.9,4.9),540,404,36,700,6);
  let f=1,mode='drain';if(t<.5)f=1;else if(t<2.9)f=lerp(1,.1,sm((t-.5)/2.4));else if(t<5.4)f=.1;else{f=lerp(.1,1,sm((t-5.4)/1.55));mode='charge';}
  if(t>6.95)f=1;
  battery(540,640,f,mode);
  line(40,gy,1040,gy,'#2a2a2a',3);
  // main
  const mx=540,sl=sm((t-.7)/1.6)*(1-sm((t-5.3)/.7));
  const shake=Math.sin(t*30)*2.5*sl*(t<2.9?1:0);
  const m0=standPose(mx,gy,sc,1,t);
  const mA=mk({sc,hx:mx+shake,hy:gy-173*sc+14*sl*sc,tor:20*sl,hd:28*sl,k:1,L:[mx-20,gy],R:[mx+20,gy],rA:[-70+10*sl,100+20*sl],rB:[70-10*sl,100+20*sl]});
  let mp=mA;
  const fr=sm((t-5.3)/.5);
  const sh0=shoulder(mA,sc);
  const hugP=mk({sc,hx:mx,hy:gy-173*sc,tor:0,k:1,L:[mx-20,gy],R:[mx+20,gy],rA:[-24,125],rB:[60,40],eB:-1});
  mp=mixP(mA,hugP,fr);
  const hc=headC(mp,sc),shd=shoulder(mp,sc);
  const gcol='#8d8d8d',gfar='#6c6c6c';
  const dr=[{x:250,c:'#6f6f6f',f:'#555',dir:1,plug:[hc[0]-34,hc[1]+14],d:0},{x:350,c:'#8a8a8a',f:'#686868',dir:1,plug:[shd[0]-10,shd[1]+60],d:.25},{x:830,c:'#8d8d8d',f:'#6e6e6e',dir:-1,plug:[hc[0]+34,hc[1]+14],d:.1}];
  const leaveT=3.0;
  dr.forEach((g,i)=>{
    const dir=g.dir,hold=mk({sc,hx:g.x,hy:gy-173*sc,tor:dir*8,k:dir,L:[g.x-15*sc*dir,gy],R:[g.x+15*sc*dir,gy],rA:[dir*60,70],rB:[dir*100,60],eA:-1,eB:-1});
    const shg=shoulder(hold,sc);
    const reach=sm((t-.2-g.d)/.5);
    const dirv=[g.plug[0]-shg[0],g.plug[1]-shg[1]],dl=Math.hypot(dirv[0],dirv[1]);
    const handT=[shg[0]+dirv[0]/dl*(UA+FA)*sc*.92,shg[1]+dirv[1]/dl*(UA+FA)*sc*.92];
    const rest=[shg[0]+dir*20,shg[1]+125*sc];
    const plugged=mixP(hold,Object.assign({},hold,{B:handT,A:[handT[0]+dir*-12,handT[1]+14],eB:dir===1?-1:1,eA:dir===1?-1:1}),0);
    const hp=Object.assign({},hold,{B:[lerp(rest[0],handT[0],reach),lerp(rest[1],handT[1],reach)],A:[lerp(rest[0]-dir*14,handT[0]-dir*8,reach),lerp(rest[1],handT[1]+16,reach)]});
    let p=hp;const wd=-dir;
    const lt=leaveT+g.d*.5;
    if(t>=lt){const w=walkPose(t,lt,g.x,360,wd,sc,120,gy);p=mixP(hp,w,sm((t-lt)/.3));}
    const hnd=p.B;
    // cable
    const endPlug=g.plug;let e=endPlug;let a=1;
    if(t<lt){const grow=sm((t-.5-g.d)/.4);e=[lerp(hnd[0],endPlug[0],grow),lerp(hnd[1],endPlug[1],grow)];a=grow>0?1:0;}
    else{const u=clamp((t-lt)/.7);e=[lerp(endPlug[0],hnd[0]-wd*30,sm(u)),lerp(endPlug[1],hnd[1]+70,sm(u))];a=1-sm((u-.5)/.5);}
    if(a>0&&t>.5){ctx.save();ctx.globalAlpha=a;const mxp=(hnd[0]+e[0])/2,myp=Math.max(hnd[1],e[1])+60;ctx.strokeStyle='#bdbdbd';ctx.lineWidth=6;ctx.lineCap='round';ctx.beginPath();ctx.moveTo(hnd[0],hnd[1]);ctx.quadraticCurveTo(mxp,myp,e[0],e[1]);ctx.stroke();
      if(t<lt&&f>.12){for(let q=0;q<3;q++){const u=((t*1.2+q/3+g.d)%1);const bx=(1-u)*(1-u)*e[0]+2*u*(1-u)*mxp+u*u*hnd[0],by=(1-u)*(1-u)*e[1]+2*u*(1-u)*myp+u*u*hnd[1];circ(bx,by,6,G);}}
      circ(e[0],e[1],9,'#fff');ctx.restore();}
    fig(p,{sc,col:g.c,far:g.f});
  });
  fig(mp,{sc});
  // friend
  if(t>=4.0){const S=120,v=360,ft=4.0,xs=1250;let p;
    if(t<ft+1.333)p=walkPose(t,ft,xs,v,-1,sc,S,gy);
    else{const fx=xs-v*1.333;const st=mk({sc,hx:fx,hy:gy-173*sc,tor:-3,k:-1,L:[fx+15*sc,gy],R:[fx-15*sc,gy],A:[fx-30,shd[1]+130],B:[shd[0]+60,shd[1]-6],eA:1,eB:-1});
      const s0=standPose(fx,gy,sc,-1,t);p=mixP(s0,st,sm((t-ft-1.4)/.5));p.hy+=Math.sin(t*2.2)*2.5;}
    fig(p,{sc,col:'#e2e2e2',far:'#b5b5b5'});}
}

const SC=[[0,6.0,t=>{ctx.translate(0,330);s1(t)}],[6.0,11.3,t=>{ctx.translate(0,300);s2(t)}],[11.3,18.1,s3],[18.1,24.0,s4],[24.0,31.01,s5]];
function render(t){ctx.setTransform(1,0,0,1,0,0);ctx.globalAlpha=1;ctx.fillStyle='#000';ctx.fillRect(0,0,W,H);
  for(const s of SC){if(t>=s[0]&&t<s[1]){const lt=t-s[0],len=s[1]-s[0];const a=Math.min(s[0]===0?1:sm(lt/.25),s[1]>30?1:sm((len-lt)/.25));ctx.save();ctx.globalAlpha=a;s[2](lt);ctx.restore();}}}
window.__hf=window.__hf||{};
const ready=document.fonts.load("700 40px 'Space Grotesk'").then(()=>document.fonts.load("500 40px 'Space Grotesk'")).then(()=>render(0));
window.addEventListener('hf-seek',e=>{const p=ready.then(()=>render(e.detail.time));if(e.detail.waitUntil)e.detail.waitUntil(p);});
window.renderAt=t=>ready.then(()=>render(t));
})();
