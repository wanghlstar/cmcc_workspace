(() => {
  'use strict';
  const root=location.origin+'/login-verification/mgt/';
  const query=new URLSearchParams(location.search);
  const challengeId=query.get('challenge_id');
  // ?auto=0 可以关掉自动拖动，回到「纯手动」的老行为。
  const auto=query.get('auto')!=='0';
  // 官方可能要好几轮滑块（二次验证）。每一轮都自动试，候选用完就整页重来一轮，
  // 最多 ROUND_MAX 轮；全部失败才通知父页把滑块显出来交给人工。
  const ROUND_MAX=6;
  const round=Math.max(1,parseInt(query.get('round')||'1',10)||1);
  const status=document.getElementById('status'),verify=document.getElementById('verify'),retry=document.getElementById('retry');
  let finished=false,failed=false,autoDone=false,autoTried=false,userTookOver=false;
  let pollTimer=null,watchTimer=null,autoMisses=0,gapList=[],gapIndex=0;
  let lastStage=1;
  function stageNumber(){
    let value=1;
    Array.prototype.slice.call(document.querySelectorAll('[id]')).forEach((node)=>{
      const match=/_basic_bg_(\d+)$/.exec(node.id);
      if(match&&Number(match[1])>value)value=Number(match[1]);
    });
    return value;
  }
  retry.addEventListener('click',()=>location.reload());
  function fail(message='官方验证加载失败，请手动重新加载。'){
    if(finished||failed)return;
    failed=true;clearTimeout(pollTimer);pollTimer=null;clearTimeout(watchTimer);watchTimer=null;
    verify.replaceChildren();status.textContent=message;retry.hidden=false;
  }
  // 自动验证连续多轮都没成：除了本页给出提示，还要通知父页把滑块显出来交给人工。
  function giveUp(message){
    fail(message);
    try{parent.postMessage({type:'app-login-captcha-failed',challenge_id:challengeId,round},location.origin);}
    catch(error){/* 父页收不到也不影响本页手动重试 */}
  }
  // 本轮的候选缺口用完了：整页重来拿一张新图继续自动试。
  function nextRound(why){
    clearTimeout(watchTimer);watchTimer=null;
    if(finished||failed||userTookOver)return;
    if(round>=ROUND_MAX){giveUp('自动验证连续 '+ROUND_MAX+' 轮没成功，请手动拖动滑块或点「重新加载验证」。');return;}
    const next=new URLSearchParams(location.search);
    next.set('round',String(round+1));
    console.log('[cap] round=%d 用尽（%s），整页重来第 %d 轮',round,why,round+1);
    status.textContent='官方要求再验证一次，正在自动重试（第 '+(round+1)+' 轮）…';
    setTimeout(()=>{location.search=next.toString();},600);
  }
  if(!challengeId){fail('登录验证已失效，请返回当前账号重新获取验证码。');retry.hidden=true;return;}

  // ---- 自动过滑块 --------------------------------------------------------
  // 官方这个滑块就是 decision-captcha 的拼图滑块（api/a 返回 type=0）：
  //   · 背景画在 #…_basic_bg_1 里的 <canvas>（300×150，已是还原后的连续图）；
  //   · 拼图块是 #…_sub-slider_1 里的 <img>（50×50，带 alpha），它的 y 就是缺口所在的 y；
  //   · 把手是 #…_basic_slider_N（60×40），官方口径 x = 10 + 把手位移，
  //     也就是拼图块左边缘在 300px 图里的坐标。
  // 定位用「拼图块 alpha 轮廓去贴背景的边缘」——不是「找最暗的 50×50 窗口」。
  // 实战教训（2026-12-14，用户那张花叶图）：缺口只有 ~41px 宽，比 50px 的窗口窄，
  // 「最暗窗口」会往旁边更暗的叶子上偏（实测选到 x=188，真实缺口在 x=157，偏 31px）；
  // 而且干扰块的「内暗外亮」对比度反而更高（45 vs 33），所以对比度不能当主判据。
  // 轮廓贴边能给出几乎为零的贴合距离（实测 0.08），稳定排在第一位。
  // 指纹、轨迹包、token 全部由官方 SDK 自己采（const-id.js + greenseer.js），
  // 这里只负责「算出位置 + 模拟一次拟人拖动」。
  const SIZE=50,BAR_MAX=300-60;

  let nullReason='',lastTop='';

  function readPieceMask(piece,pw){
    const off=document.createElement('canvas');
    off.width=pw;off.height=pw;
    const ctx=off.getContext('2d',{willReadFrequently:true});
    ctx.clearRect(0,0,pw,pw);
    ctx.drawImage(piece,0,0,pw,pw);
    const d=ctx.getImageData(0,0,pw,pw).data;
    const mask=new Uint8Array(pw*pw);
    let count=0;
    for(let i=0;i<pw*pw;i+=1){if(d[i*4+3]>=128){mask[i]=1;count+=1;}}
    // 全透明或几乎全不透明都说明这张图没有可用的 alpha，交给亮度法兜底。
    if(count<200||count>pw*pw-50)return null;
    return mask;
  }

  function boundaryPoints(mask,pw){
    const pts=[];
    for(let y=0;y<pw;y+=1){
      for(let x=0;x<pw;x+=1){
        if(!mask[y*pw+x])continue;
        if((x>0&&!mask[y*pw+x-1])||(x<pw-1&&!mask[y*pw+x+1])||
           (y>0&&!mask[(y-1)*pw+x])||(y<pw-1&&!mask[(y+1)*pw+x]))pts.push(x,y);
      }
    }
    return pts;
  }

  function blur3(gray,w,h){
    const tmp=new Float32Array(w*h),out=new Float32Array(w*h);
    for(let y=0;y<h;y+=1){
      for(let x=0;x<w;x+=1){
        const i=y*w+x;
        tmp[i]=((x>0?gray[i-1]:gray[i])+2*gray[i]+(x<w-1?gray[i+1]:gray[i]))/4;
      }
    }
    for(let y=0;y<h;y+=1){
      for(let x=0;x<w;x+=1){
        const i=y*w+x;
        out[i]=((y>0?tmp[i-w]:tmp[i])+2*tmp[i]+(y<h-1?tmp[i+w]:tmp[i]))/4;
      }
    }
    return out;
  }

  function sobelEdges(gray,w,h,thresh){
    const edges=new Uint8Array(w*h);
    for(let y=1;y<h-1;y+=1){
      for(let x=1;x<w-1;x+=1){
        const i=y*w+x;
        const gx=(gray[i-w+1]+2*gray[i+1]+gray[i+w+1])-(gray[i-w-1]+2*gray[i-1]+gray[i+w-1]);
        const gy=(gray[i+w-1]+2*gray[i+w]+gray[i+w+1])-(gray[i-w-1]+2*gray[i-w]+gray[i-w+1]);
        if(Math.sqrt(gx*gx+gy*gy)>thresh)edges[i]=1;
      }
    }
    return edges;
  }

  // 到最近边缘像素的近似欧氏距离（两遍 chamfer，上限 4）。
  function chamfer(edges,w,h){
    const d=new Float32Array(w*h);
    for(let i=0;i<w*h;i+=1)d[i]=edges[i]?0:99;
    const DIAG=1.4142;
    for(let y=0;y<h;y+=1){
      for(let x=0;x<w;x+=1){
        const i=y*w+x;let v=d[i];
        if(v===0)continue;
        if(x>0)v=Math.min(v,d[i-1]+1);
        if(y>0){
          v=Math.min(v,d[i-w]+1);
          if(x>0)v=Math.min(v,d[i-w-1]+DIAG);
          if(x<w-1)v=Math.min(v,d[i-w+1]+DIAG);
        }
        d[i]=v;
      }
    }
    for(let y=h-1;y>=0;y-=1){
      for(let x=w-1;x>=0;x-=1){
        const i=y*w+x;let v=d[i];
        if(v===0)continue;
        if(x<w-1)v=Math.min(v,d[i+1]+1);
        if(y<h-1){
          v=Math.min(v,d[i+w]+1);
          if(x<w-1)v=Math.min(v,d[i+w+1]+DIAG);
          if(x>0)v=Math.min(v,d[i+w-1]+DIAG);
        }
        d[i]=v;
      }
    }
    for(let i=0;i<w*h;i+=1)if(d[i]>4)d[i]=4;
    return d;
  }

  function dilate(mask,pw,r){
    let cur=mask;
    for(let k=0;k<r;k+=1){
      const next=new Uint8Array(pw*pw);
      for(let y=0;y<pw;y+=1){
        for(let x=0;x<pw;x+=1){
          let on=0;
          for(let dy=-1;dy<=1&&!on;dy+=1){
            for(let dx=-1;dx<=1;dx+=1){
              const yy=y+dy,xx=x+dx;
              if(yy<0||xx<0||yy>=pw||xx>=pw)continue;
              if(cur[yy*pw+xx]){on=1;break;}
            }
          }
          next[y*pw+x]=on;
        }
      }
      cur=next;
    }
    return cur;
  }

  function erode(mask,pw,r){
    const inv=new Uint8Array(pw*pw),out=new Uint8Array(pw*pw);
    for(let i=0;i<pw*pw;i+=1)inv[i]=mask[i]?0:1;
    const grown=dilate(inv,pw,r);
    for(let i=0;i<pw*pw;i+=1)out[i]=grown[i]?0:1;
    return out;
  }

  // 主定位：轮廓贴边。返回按贴合距离升序的候选（最多 3 个），拿不到 alpha 时返回 null。
  function locateByContour(data,width,height,band,piece,pw){
    const mask=readPieceMask(piece,pw);
    if(!mask)return null;
    const pts=boundaryPoints(mask,pw);
    if(pts.length<80)return null;
    const gray=new Float32Array(width*height);
    for(let i=0;i<width*height;i+=1)gray[i]=(data[i*4]+data[i*4+1]+data[i*4+2])/3;
    const dist=chamfer(sobelEdges(blur3(gray,width,height),width,height,60),width,height);
    const inside=erode(mask,pw,2),grown=dilate(mask,pw,2);
    const inPts=[],outPts=[];
    for(let y=0;y<pw;y+=1){
      for(let x=0;x<pw;x+=1){
        const i=y*pw+x;
        if(inside[i])inPts.push(x,y);
        else if(grown[i]&&!mask[i])outPts.push(x,y);
      }
    }
    if(inPts.length<40||outPts.length<40)return null;
    const yLo=Math.max(0,band-4),yHi=Math.min(height-pw,band+4);
    const cands=[];
    for(let x=0;x<=width-pw;x+=1){
      let bestMean=Infinity,bestY=band,bestSup=0;
      for(let y=yLo;y<=yHi;y+=1){
        let total=0,hit=0,n=0;
        for(let k=0;k<pts.length;k+=2){
          const px=pts[k]+x,py=pts[k+1]+y;
          if(px<0||px>=width||py<0||py>=height)continue;
          const v=dist[py*width+px];
          total+=v;n+=1;if(v<=2)hit+=1;
        }
        if(!n)continue;
        const mean=total/n;
        if(mean<bestMean){bestMean=mean;bestY=y;bestSup=hit/n;}
      }
      if(bestMean>1.5||bestSup<0.8)continue;
      let gi=0,go=0;
      for(let k=0;k<inPts.length;k+=2){
        const px=inPts[k]+x,py=inPts[k+1]+bestY;
        if(px>=0&&px<width&&py>=0&&py<height)gi+=gray[py*width+px];
      }
      for(let k=0;k<outPts.length;k+=2){
        const px=outPts[k]+x,py=outPts[k+1]+bestY;
        if(px>=0&&px<width&&py>=0&&py<height)go+=gray[py*width+px];
      }
      // 对比度只用来剔除「贴边但内外一样亮」的位置，不参与排序（干扰块常常更暗）。
      if(go/(outPts.length/2)-gi/(inPts.length/2)<=30)continue;
      cands.push({x,score:bestMean,support:bestSup,y:bestY});
    }
    if(!cands.length)return null;
    cands.sort((a,b)=>a.score-b.score);
    const list=[];
    for(const item of cands){
      if(list.every((old)=>Math.abs(item.x-old.x)>=pw*0.6))list.push(item);
      if(list.length>=3)break;
    }
    return list.length?list:null;
  }

  // 兜底：拿不到拼图块 alpha 时，用「暗区左边缘」而不是「最暗窗口」。
  function locateByDarkness(data,width,height,band){
    const col=new Float32Array(width);
    for(let x=0;x<width;x+=1){
      let total=0,count=0;
      for(let dy=0;dy<SIZE;dy+=1){
        const y=band+dy;
        if(y<0||y>=height)continue;
        const offset=(y*width+x)*4;
        total+=(data[offset]+data[offset+1]+data[offset+2])/3;count+=1;
      }
      col[x]=count?total/count:0;
    }
    const sorted=Array.prototype.slice.call(col).sort((a,b)=>a-b);
    const median=sorted[Math.floor(sorted.length/2)];
    const limit=median-12;
    const runs=[];
    let start=-1;
    for(let x=0;x<=width;x+=1){
      const dark=x<width&&col[x]<limit;
      if(dark&&start<0)start=x;
      if(!dark&&start>=0){runs.push({start,end:x-1,len:x-start});start=-1;}
    }
    const usable=runs.filter((run)=>run.len>=22).sort((a,b)=>b.len-a.len);
    if(!usable.length)return null;
    return usable.slice(0,3).map((run)=>({x:run.start,score:run.len,support:1}));
  }

  function findGaps(){
    nullReason='';
    const stage=stageNumber();
    const canvas=document.querySelector('[id$="_basic_bg_'+stage+'"] canvas')||document.querySelector('canvas');
    const piece=document.querySelector('[id$="_sub-slider_'+stage+'"] img');
    if(!canvas||!piece){nullReason='no-dom';return [];}
    let context;
    try{context=canvas.getContext('2d',{willReadFrequently:true});}catch(error){nullReason='no-ctx';return [];}
    let image;
    try{image=context.getImageData(0,0,canvas.width,canvas.height);}catch(error){nullReason='tainted';return [];}
    const width=canvas.width,height=canvas.height;
    if(width<SIZE*2||height<SIZE){nullReason='tiny';return [];}
    const box=canvas.getBoundingClientRect(),pieceBox=piece.getBoundingClientRect();
    if(!box.height||!box.width||!pieceBox.width){nullReason='zero-box';return [];}
    const band=Math.round((pieceBox.top-box.top)*height/box.height);
    const pw=Math.max(16,Math.round(pieceBox.width*width/box.width))||SIZE;
    const data=image.data;
    let list=null,how='contour';
    try{list=locateByContour(data,width,height,band,piece,pw);}
    catch(error){nullReason='contour:'+(error&&error.name);list=null;}
    if(!list){
      how='dark';
      try{list=locateByDarkness(data,width,height,band);}
      catch(error){nullReason='dark:'+(error&&error.name);list=null;}
    }
    if(!list||!list.length){nullReason=nullReason||'no-candidate';return [];}
    lastTop=list.map((item)=>item.x+':'+(+item.score).toFixed(2)).join(',');
    console.log('[cap] locate=%s band=%d pw=%d top=%s',how,band,pw,lastTop);
    return list;
  }

  function grip(){
    const stage=stageNumber();
    const nodes=Array.prototype.slice.call(document.querySelectorAll('[id]'))
      .filter((node)=>/_basic_slider_\d+$/.test(node.id));
    return nodes.find((node)=>node.id.endsWith('_'+stage))||nodes[nodes.length-1]||null;
  }

  function fire(type,node,x,y){
    node.dispatchEvent(new MouseEvent(type,{bubbles:true,cancelable:true,clientX:x,clientY:y,view:window}));
    try{
      const pointer=type==='mousedown'?'pointerdown':type==='mouseup'?'pointerup':'pointermove';
      node.dispatchEvent(new PointerEvent(pointer,{bubbles:true,cancelable:true,clientX:x,clientY:y,view:window,pointerId:1}));
    }catch(error){/* 没有 PointerEvent 就只用鼠标事件 */}
  }

  function sleep(ms){return new Promise((resolve)=>setTimeout(resolve,ms));}

  // 拼图块当前左边缘在 300px 图里的坐标（拖动过程中实时读，SDK 失败后复位也成立）。
  function pieceLeft(){
    const stage=stageNumber();
    const canvas=document.querySelector('[id$="_basic_bg_'+stage+'"] canvas')||document.querySelector('canvas');
    const piece=document.querySelector('[id$="_sub-slider_'+stage+'"] img');
    if(!canvas||!piece)return null;
    const cbox=canvas.getBoundingClientRect(),pbox=piece.getBoundingClientRect();
    if(!cbox.width)return null;
    return (pbox.left-cbox.left)*300/cbox.width;
  }

  // 拖动分三段：
  //   1) 标定——先推一小段，量出「把手位移 → 拼图块位移」的真实比例。
  //      官方 SDK 这个比例不是 1:1（服务端解法里要在 0.9/1.1/1.2 里挑一个使
  //      10 + 把手位移×系数 落在缺口上），按 1:1 算会系统性偏 10~20%。
  //   2) 规划——按标定出的系数算出把手总行程，用一条缓入缓出的曲线走完，
  //      轨迹保持平滑（不靠一步步抖动去凑位置，风控更友好）。
  //   3) 校正——走完后量一次实际位置，偏了就在松手前补一小段。
  async function autoDrag(){
    if(autoDone||finished||failed)return;
    const node=grip();
    if(!gapList.length)gapList=findGaps();
    if(!gapList.length||!node){
      autoMisses+=1;
      if(autoMisses<=2||autoMisses===25)console.log('[cap] miss=%d reason=%s grip=%s',autoMisses,nullReason,!!node);
      if(autoMisses>25){pollTimer=null;nextRound('no-dom');return;}
      pollTimer=setTimeout(autoDrag,400);return;
    }
    const gap=gapList[gapIndex];
    autoDone=true;autoTried=true;
    lastStage=stageNumber();
    clearTimeout(pollTimer);pollTimer=null;
    const box=node.getBoundingClientRect();
    const startX=box.left+box.width/2,startY=box.top+box.height/2;
    const target=gap.x;
    const from=pieceLeft();
    if(from===null){nextRound('no-piece');return;}
    status.textContent='正在自动拖动官方滑块…';
    fire('mousedown',node,startX,startY);
    await sleep(70+Math.random()*60);            // 按下后先顿一下，像人一样

    // ---- 1) 标定系数 ----
    let handleX=startX,ratio=1;
    const probe=14;
    const before=pieceLeft();
    handleX+=probe;
    fire('mousemove',document,handleX,startY+1);
    await sleep(60+Math.random()*40);
    const after=pieceLeft();
    if(before!==null&&after!==null){
      const measured=(after-before)/probe;
      if(measured>0.5&&measured<2.2)ratio=measured;   // 量不到就退回 1:1
    }

    // ---- 2) 按系数规划剩下的行程 ----
    let remain=target-(after===null?from:after);
    const totalHandle=Math.max(0,Math.min(remain/ratio,BAR_MAX));
    const steps=Math.max(16,Math.min(40,Math.round(totalHandle/5)));
    const baseX=handleX;
    for(let step=1;step<=steps;step+=1){
      const progress=step/steps;
      // 缓入缓出：起步慢、中段快、收尾减速
      const eased=progress<0.5
        ?4*progress*progress*progress
        :1-Math.pow(-2*progress+2,3)/2;
      handleX=baseX+totalHandle*eased;
      fire('mousemove',document,handleX,startY+Math.sin(progress*Math.PI*2.2)*1.8);
      await sleep(26+Math.random()*30);          // 每步 26~56ms，整段约 0.9~1.4 秒
    }

    // ---- 3) 闭环校正：量实际位置，偏了就在松手前补 ----
    let pos=pieceLeft();
    let fixes=0;
    while(pos!==null&&Math.abs(target-pos)>1.2&&fixes<4){
      const delta=Math.max(-16,Math.min(16,(target-pos)/ratio));
      handleX+=delta;fixes+=1;
      fire('mousemove',document,handleX,startY+(Math.random()-0.5)*2);
      await sleep(70+Math.random()*60);
      pos=pieceLeft();
    }

    await sleep(180+Math.random()*160);          // 松手前对一下位置
    fire('mouseup',document,handleX,startY);
    console.log('[cap] go target=%d from=%d ratio=%s handle=%d final=%s fixes=%d round=%d attempt=%d/%d top=%s',
      target,Math.round(from),ratio.toFixed(3),Math.round(handleX-startX),
      pos===null?'?':Math.round(pos*10)/10,fixes,round,gapIndex+1,gapList.length,lastTop);

    // 看门狗：官方既没回 success 也没回 fail、拼图块又复位了，就当这次没中。
    // 这样即使 SDK 漏回调也不会卡死在原地。
    clearTimeout(watchTimer);
    watchTimer=setTimeout(()=>{
      watchTimer=null;
      if(finished||failed||userTookOver)return;
      const now=pieceLeft();
      const stageChanged=stageNumber()!==lastStage;
      if(now===null||(!stageChanged&&Math.abs(now-from)>4))return;   // 拼图块没复位 = 官方还在处理，别打扰
      console.log('[cap] watch 无回执且拼图块已复位 round=%d attempt=%d/%d',round,gapIndex+1,gapList.length);
      if(stageChanged){
        gapList=[];gapIndex=0;
        status.textContent='官方要求二次验证，正在自动拖动新滑块…';
        autoDone=false;autoTried=false;
        autoDrag();
      }else if(gapList[gapIndex+1]){
        gapIndex+=1;autoDone=false;autoTried=false;
        status.textContent='官方没有回执，正在换缺口位置再试…';
        autoDrag();
      }else{
        nextRound('watch');
      }
    },3200);
  }

  // 用户真的动手了就把控制权交回去（我们自己派发的事件 isTrusted=false，不算）。
  verify.addEventListener('mousedown',(event)=>{
    if(finished||failed||!event.isTrusted)return;
    userTookOver=true;autoDone=true;
    clearTimeout(pollTimer);pollTimer=null;clearTimeout(watchTimer);watchTimer=null;
    status.textContent='请手动拖动官方滑块，通过后将继续本次登录。';
  },true);

  const script=document.createElement('script');
  script.src=root+'decision-captcha/zw-captcha/index.js';script.onerror=()=>fail();
  script.onload=()=>{
    if(failed||finished)return;
    status.textContent=auto?'正在准备官方滑块验证…':'请手动拖动官方滑块，通过后将继续本次登录。';
    if(!window._zw?.Captcha){fail();return;}
    window._zw.Captcha(verify,{
      appId:'02aecbb71abe2113e42a602056797e09',language:'cn',isSaaS:false,showVoice:false,
      apiServer:root+'decision-captcha',constIDServer:root+'decision-engine/udid/m1',
      constID_js:root+'decision-captcha/zw-captcha/libs/const-id.js',
      ua_js:root+'decision-captcha/zw-captcha/libs/greenseer.js',
      path:root+'decision-captcha/zw-captcha/',style:'embed',width:Math.min(300,document.documentElement.clientWidth-16),
      success(token){
        clearTimeout(watchTimer);watchTimer=null;
        console.log('[cap] success round=%d token=%d chars',round,String(token||'').length);
        if(finished||failed)return;
        if(typeof token!=='string'||!token||token.length>4096){fail('官方未返回有效验证结果，请重新加载验证。');return;}
        finished=true;status.textContent='验证通过，正在核对登录结果…';
        parent.postMessage({type:'app-login-captcha-success',challenge_id:challengeId,token},location.origin);
      },
      fail(){
        clearTimeout(watchTimer);watchTimer=null;
        console.log('[cap] sdk-fail round=%d autoTried=%s attempt=%d/%d',round,autoTried,gapIndex+1,gapList.length);
        // 没拖过就失败（SDK 自己加载/初始化出问题）不算「没猜中」，直接停，别空转。
        if(userTookOver||!autoTried){fail('验证未通过，请手动重新加载后再试。');return;}
        // 自动拖过没中：换下一个候选缺口；都试完就整页重来一轮，继续自动。
        gapIndex+=1;
        if(gapList[gapIndex]){
          autoDone=false;autoTried=false;
          status.textContent='自动滑块没中，正在换缺口位置再试…';
          setTimeout(autoDrag,600);
          return;
        }
        nextRound('sdk-fail');
      },
      failSafe:()=>fail(),
    }).on('loadFail',()=>fail());
    if(auto)pollTimer=setTimeout(autoDrag,700);
  };
  document.head.append(script);
})();
