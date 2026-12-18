'use strict';
const $ = q=>document.querySelector(q), $$=q=>Array.from(document.querySelectorAll(q));
const paths={review:'M5 3h14v18H5zM8 12l3 3 5-6',stack:'M2 7l10-5 10 5-10 5zM2 12l10 5 10-5M2 17l10 5 10-5',lock:'M4 10h16v12H4zM7 10V7a5 5 0 0 1 10 0v3m-5 5v2',doc:'M5 2h10l4 4v16H5zM9 11h6m-6 5h6',search:'M18 10a8 8 0 1 1-16 0 8 8 0 0 1 16 0zM16 16l6 6',refresh:'M20 9A9 9 0 0 0 5 6L3 8m0-5v5h5m-5 7a9 9 0 0 0 15 3l3-3m0 5v-5h-5'};
function icon(name){return '<svg width="19" height="19" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="1.8"><path d="'+paths[name]+'"/></svg>'}
$$('[data-icon]').forEach(el=>el.innerHTML=icon(el.dataset.icon));
const esc=s=>String(s??'').replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('>','&gt;').replaceAll('"','&quot;').replaceAll("'",'&#39;');
const stamp=t=>new Date(t*1000).toLocaleString('zh-CN',{month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',hour12:false});
const tag=(txt,c='')=>'<span class="tag '+c+'">'+esc(txt)+'</span>';
const E=id=>'E'+String(id).padStart(4,'0');
let reviewing=null;
let space='我的空间',view='events',offset=0,path=null,state,editing,toastTimer,selected=null,revision=0,reading=0;
const headers={'Content-Type':'application/json','X-Memory-Token':$('meta[name=token]').content};
async function api(action,body={}){
  const res=await fetch('/api',{method:'POST',headers,body:JSON.stringify({action,space,...body})});
  const data=await res.json(); if(!res.ok)throw new Error(data.error||'本机服务未响应');return data;
}
function notice(text){clearTimeout(toastTimer);$('#toast').textContent=text;$('#toast').hidden=false;toastTimer=setTimeout(()=>$('#toast').hidden=true,4200)}
function notifyError(e){notice(e.message||'操作失败，请检查本地服务')}
function reset(){offset=0;path=null;selected=null}
function changeView(v){
 view=v;reset();
 if(v==='chat'||location.hash==='#chat')history.replaceState(null,'',v==='chat'?'#chat':location.pathname);
 return render()
}
async function render(initial=false){
 const rev=++revision;
 const data=await api('state',{view,offset,path});if(rev!==revision)return;
 if(initial){
   let target=localStorage.getItem('memorySpace');
   if(data.mode&&location.hash==='#chat')view='chat';
   if(!data.spaces.includes(target))target=(data.demo&&!data.stats.raw&&!data.stats.permanent)?'示例空间':'我的空间';
   if(space!==target){space=target;return render()}
 }
 const legacy=!data.cycle;
 if(legacy)data.stats.drafts=0;
 state=data;
 const {stats:s,mode,hour}=state;
 $('[data-view="chat"]').hidden=!mode;
 $('[data-view="drafts"]').hidden=legacy;
 document.body.classList.toggle('chatview',view==='chat');
 $('#space').innerHTML=state.spaces.map(n=>'<option>'+esc(n)+'</option>').join('');$('#space').value=space;
 for(const t of ['events','permanent','raw','drafts'])$('#'+t+'Count').textContent=s[t];
 $$('[data-view]').forEach(el=>el.classList.toggle('active',el.dataset.view===view));
 $('#mode').textContent=mode?'模型 · '+mode:'本地规则 · 离线';
 $('#schedule').textContent=hour===null?'自动整理已关闭':'每日 '+state.at+' 整理 · 设置';$('#schedule').disabled=hour===null;
 if(legacy){$('#schedule').textContent='旧版服务 · 重启后更新';$('#schedule').disabled=true}
 $('#title').textContent={chat:'对话',drafts:'待确认',events:'动态层',raw:'原始记录',permanent:'永固层',search:'记忆唤醒'}[view];
 $('#meta').textContent={drafts:s.drafts+' 条候选 · 确认后才可被长期检索，拒绝不删除原文',events:s.events+' 条事件 · '+s.trees+' 棵事件树 · '+state.categories.length+' 组分类',raw:s.raw+' 条原文 · '+s.pending+' 条待整理',permanent:s.permanent+' 条生效规则 · 仅限人工植入',search:'测试检索过程，本次提问不会写入记忆。'}[view];
 $('#review').disabled=(!s.pending&&!s.permanent)||!!reviewing||state.busy;$('#review').hidden=view==='search';
 $('#reorganize').hidden=view!=='events'||!mode||!s.events||!data.canReorganize;
 $('#reorganize').disabled=!!reviewing||state.busy;
 $('#review').innerHTML=icon('refresh')+(reviewing===space||state.busy?'整理中…':'立即整理'+(s.pending?'（'+s.pending+'）':''));
 $('#add').hidden=view==='search'||view==='drafts';$('#add').textContent=view==='permanent'?'＋ 植入规则':'＋ 录入记录';
 const hints=[];
 if(legacy){hints.push('当前服务仍在使用旧版整理方式。重启工作台后即可使用千轮归档和人工审核。');$('#review').hidden=true}
 if(space==='示例空间'&&state.demo)hints.push('这里是虚构示例。切到「我的空间」即可从空白记录开始。');
 if(reviewing===space||state.busy)hints.push('正在整理原文，生成的候选会出现在「待确认」。');
 else if(s.pending&&view!=='permanent')hints.push('有 '+s.pending+' 条原文待整理。确认候选后才进入动态层。');
 if(s.drafts&&view==='events')hints.push('有 '+s.drafts+' 条候选，请前往「待确认」审核。');
 if(state.failure)hints.push('上次定时整理未完成，将自动重试。');
 if(mode)hints.push('启用了模型，整理与唤醒会将相关内容发往配置的模型服务。');
 $('#note').hidden=!hints.length;$('#note').textContent=hints.join(' ');
 if(view==='chat'){
   $('#note').hidden=true;$('#add').hidden=true;
   $('#meta').textContent=cycleText(state.cycle);
   $('#review').hidden=legacy||!s.pending;
   await chatView(rev);
   return
 }
 if(view==='events')await events();
 else if(view==='search')searchView();
 else if(view==='drafts')draftView();
 else list();
}
function pager(){return offset||state.more?'<div class="pager"><button id="prev" '+(!offset?'disabled':'')+'>上一页</button><small>第 '+(1+offset/30)+' 页</small><button id="next" '+(!state.more?'disabled':'')+'>下一页</button></div>':''}
function empty(title,body,iconName){return '<div class="panel empty">'+icon(iconName)+'<h2>'+esc(title)+'</h2><p class="muted">'+esc(body)+'</p></div>'}
function cycleText(c){
 if(!c)return space+' · 旧版服务，重启后启用千轮上下文';
 return space+' · 本轮 '+c.rounds+' / '+c.limit+' · 已压缩 '+c.cycles+' 次 · 已归档 '+c.archived+' 轮'+(c.buffered?' · 窗口保护已启用':'')
}
function adjustmentView(d){
 const {id,old,target:t,reason}=d.adjust;
 const rows=[];
 if(t.major)rows.push(esc(d.major+' / '+d.minor)+' → '+esc(t.major+' / '+t.minor));
 if(Object.hasOwn(t,'parent')){
   const was=old.parent?'承接 '+E(old.parent):'起点';
   const next=t.parent?'承接 '+E(t.parent)+'「'+esc(t.parent_summary)+'」':'独立成树';
   rows.push(esc(d.tree)+' · '+was+' → '+esc(t.tree)+' · '+next);
   rows.push('包含当前事件和后续分支，共 '+old.count+' 条');
 }
 return '<div class="adjust">'+tag(d.kind,'blue')+'　<button class="jump" data-goto="'+id+'">查看 '+E(id)+' ↗</button>'+
   rows.map(x=>'<div>'+x+'</div>').join('')+(reason?'<div class="muted">'+esc(reason)+'</div>':'')+'</div>'
}
function draftView(){
 const items=state.items;
 if(!items.length){
   $('#content').innerHTML=empty('暂无待确认记忆',state.stats.pending?'点击「立即整理」提取候选，或等待每日整理。':'新提取的记忆会在这里等待你确认。','review');
   return
 }
 const cards=items.map(r=>{
   const d=r.spec;
   const relation=d.parent?(d.parent<0?'承接候选 #'+(-d.parent):'承接 '+E(d.parent)):'新事件树';
   return '<article class="raw proposal"><label><input type="checkbox" class="pick" value="'+r.id+'"><span>#'+r.id+'　'+esc(d.summary)+'</span></label>'+
      (d.adjust?adjustmentView(d):'<small>'+esc(d.major)+' / '+esc(d.minor)+'　·　'+esc(d.kind)+'　·　'+esc(d.tree)+' · '+relation+'</small>')+
      (d.key?'<div class="fact">'+tag(d.key+' → '+d.value,'blue')+'</div>':'')+
      '<p class="quote">'+esc(d.quote)+'</p><div class="row"><small>R'+r.raw_id+' · '+(r.role==='user'?'用户':'助手')+' · '+stamp(r.ts)+'</small>'+
      '<div class="actions"><button data-reject="'+r.id+'">拒绝</button><button data-accept="'+r.id+'" class="primary">'+(d.adjust?'确认调整':'确认入库')+'</button></div></div></article>'
 }).join('');
 $('#content').innerHTML='<div class="panel"><div class="head draftbar"><label><input type="checkbox" id="pickAll"> 全选本页</label><div class="actions"><button id="rejectMany" disabled>拒绝所选</button><button id="acceptMany" class="primary" disabled>确认所选</button></div></div>'+cards+pager()+'</div>';
 const picks=()=>$$('.pick:checked').map(b=>+b.value);
 function sync(){const n=picks().length;$('#pickAll').checked=n===items.length;$('#pickAll').indeterminate=n>0&&n<items.length;$('#acceptMany').disabled=$('#rejectMany').disabled=!n}
 $('#pickAll').onchange=e=>{$$('.pick').forEach(b=>b.checked=e.target.checked);sync()};
 $$('.pick').forEach(b=>b.onchange=sync);
 let busy=false;
 async function decide(ids,accept){
   if(busy)return;
   busy=true;
   const rev=revision;
   try{
     const result=await api('decide',{ids,accept});
     if(rev!==revision)return;
     if(offset&&ids.length===items.length&&!state.more)offset-=30;
     await render();
     notice(accept?[result.created?'新增 '+result.created+' 条记忆':'',result.adjusted?'调整 '+result.adjusted+' 项分类或事件关系':''].filter(Boolean).join('，'):'已拒绝 '+result.processed+' 条候选，原文已保留。')
   }catch(e){notifyError(e)}finally{busy=false}
 }
 $('#acceptMany').onclick=()=>decide(picks(),true);
 $('#rejectMany').onclick=()=>decide(picks(),false);
 $$('[data-accept]').forEach(b=>b.onclick=()=>decide([+b.dataset.accept],true));
 $$('[data-reject]').forEach(b=>b.onclick=()=>decide([+b.dataset.reject],false))
}
function list(){

 const body=state.items.map(r=>{
 if(view==='raw')return '<div class="raw"><div class="row"><div>'+tag(r.role==='user'?'用户':'助手','blue')+' '+tag(r.method?(r.method+' · '+r.extracted+' 条事件'+(r.proposed?' · '+r.proposed+' 条待确认':'')):'待整理',r.method?'green':'gold')+'</div><small>R'+r.id+' · '+stamp(r.ts)+'</small></div><p>'+esc(r.content)+'</p></div>';
 const active=r.active;
 return '<div class="raw"><div class="row"><strong>'+esc(r.name)+'　'+tag((r.major||'永固规则')+' / '+(r.minor||'未分类'))+' '+tag(active?'生效中':'历史版本',active?'green':'')+'</strong><small>'+stamp(r.ts)+'</small></div><p>'+esc(r.value)+'</p></div>'
 }).join('');
 $('#content').innerHTML=body?'<div class="panel">'+body+pager()+'</div>':view==='raw'?empty('还没有原文','点击「录入记录」保存第一条内容。','doc'):empty('还没有永固规则','点击「植入规则」添加需要长期遵守的认知。','lock');
}
async function events(){
 if(!state.items.length){
   const pending=state.stats.pending;
   $('#content').innerHTML=empty(reviewing===space?'正在整理记忆…':pending?'有原文等待整理':state.stats.drafts?'有记忆等待确认':'先记一件事',pending||state.stats.drafts?'整理后请到「待确认」审核候选。':state.mode?'录入一段话，整理并确认入库后，去左侧「记忆唤醒」提问。':'先录入一条记录，再整理到动态层。','stack');
   if(!pending&&state.mode){
     const button=document.createElement('button');button.textContent='试填一条练琴的例子';
     button.onclick=()=>{openEditor('record');$('#text').value='我每周六上午都去松林公园练小提琴。'};
     $('.empty').append(button);
   }return
 }
 const cat=state.categories.map((c,i)=>'<option value="'+i+'" '+(path&&c.major===path[0]&&c.minor===path[1]?'selected':'')+'>'+esc(c.major)+' / '+esc(c.minor)+' · '+c.n+'</option>').join('');
 const items=state.items.map(e=>'<button class="entry" data-eid="'+e.id+'"><span class="row"><span>'+tag(e.kind,'blue')+' '+(e.superseded?tag('历史'):e.fact_key&&Object.hasOwn(state.fixed,e.fact_key)?tag('永固层优先','gold'):'')+'</span><small>'+stamp(e.ts)+'</small></span><span class="desc">'+esc(e.summary)+'</span><span class="stamp">'+esc(e.major)+' / '+esc(e.minor)+'　·　'+E(e.id)+'</span></button>').join('');
 $('#content').innerHTML='<div class="split"><div class="panel"><div class="head"><h3>记忆事件</h3><select id="cat" aria-label="筛选分类"><option value="">全部分类</option>'+cat+'</select></div><div id="entries">'+items+'</div>'+pager()+'</div><div class="panel pad" id="detail"></div></div>';
 $('#cat').onchange=e=>{const c=state.categories[e.target.value];path=c?[c.major,c.minor]:null;offset=0;selected=null;render().catch(notifyError)};
 if(state.mode){const go=document.createElement('button');go.textContent='去查记忆 →';go.className='jump';go.onclick=()=>changeView('search').catch(notifyError);$('.head h3').after(go)}
 await detail(selected??state.items[0].id);
}
function treeRows(nodes,id){
 const children=new Map();
 for(const n of nodes){
   if(!children.has(n.parent))children.set(n.parent,[]);
   children.get(n.parent).push(n);
 }
 const stack=(children.get(null)||[]).map(n=>[n,0]).reverse(),lines=[];
 while(stack.length){
   const [n,level]=stack.pop();
   const indent=Math.min(level,8)*16;
   lines.push('<button class="'+(n.id===id?'selected':'')+'" style="margin-left:'+indent+'px;width:calc(100% - '+indent+'px)" data-eid="'+n.id+'"><small>'+E(n.id)+'　'+stamp(n.ts)+(n.parent?'　承接 '+E(n.parent):'　起点')+'</small>'+esc(n.summary)+'</button>');
   const group=children.get(n.id)||[];
   for(let i=group.length-1;i>=0;i--)stack.push([group[i],level+1]);
 }
 return lines.join('')
}
async function detail(id){
 const current=++reading,rev=revision;const data=await api('detail',{id});if(rev!==revision||current!==reading)return;
 selected=id;$$('.entry').forEach(b=>b.classList.toggle('selected',+b.dataset.eid===id));
 const {item:e,nodes,links,raw,moves}=data;
 const labels=Object.entries(e.labels).map(([key,values])=>tag(key+' · '+values.join('、'))).join('');
 const tree=treeRows(nodes,id);
 const history=(data.branches||[]).map(b=>'<small>'+stamp(b.ts)+'　'+esc(b.before_tree)+' → '+esc(b.after_tree)+'　'+(b.branch===id?(b.before_parent?E(b.before_parent):'起点')+' → '+(b.after_parent?E(b.after_parent):'起点'):'随 '+E(b.branch)+' 移动')+'　'+esc(b.reason)+'</small>').join('');
 const linked=links.map(x=>{const other=x.source===id?x.target:x.source;return '<button class="jump" data-eid="'+other+'">'+esc(x.relation)+' · '+E(other)+'</button>'}).join(' ');
 const conflict=e.fact_key&&Object.hasOwn(state.fixed,e.fact_key);
 $('#detail').innerHTML='<div class="row"><span class="path">'+esc(e.major)+'　/　'+esc(e.minor)+'</span><span class="id">'+E(id)+'</span></div><h2>'+esc(e.summary)+'</h2>'+
 '<div class="tags">'+tag(e.kind,'blue')+tag('可信度 '+Math.round(e.confidence*100)+'%')+(e.superseded?tag('已有新记录','gold'):'')+labels+'</div>'+
 (e.fact_key?'<p>'+esc(e.fact_key)+'　'+esc(e.fact_value)+(conflict?'　'+tag('永固层优先','gold'):'')+'</p>':'')+
 '<span class="sub">原文依据 · R'+raw.id+' · '+(raw.role==='user'?'用户':'助手')+' · '+stamp(raw.ts)+'</span><p class="quote">'+esc(e.quote)+'</p>'+
 (raw.content!==e.quote?'<details><summary>完整原文</summary><p class="quote">'+esc(raw.content)+'</p></details>':'')+
 '<div class="section"><div class="row"><h3>事件树 · '+esc(e.tree)+'</h3>'+tag(e.tree_state,e.tree_state==='待确认'?'gold':'green')+'</div><div class="tree">'+tree+'</div></div>'+
 (linked?'<div class="section">相关事件　'+linked+'</div>':'')+
 '<details class="section"><summary>查看权重、分类与事件树变动</summary><div class="tags">'+tag('重要性 '+e.importance)+tag('情绪 '+e.emotion)+tag('影响 '+e.impact)+tag('印证 '+e.repetitions+' 次')+'</div>'+
 (moves.map(m=>'<small>'+stamp(m.ts)+'　'+esc(JSON.parse(m.before_path).join(' / '))+' → '+esc(JSON.parse(m.after_path).join(' / '))+'</small>').join('')||'<small>分类未变动</small>')+history+'</details>';
}
function searchView(){
 $('#content').innerHTML='<div class="panel pad"><form id="ask"><textarea id="q" maxlength="1000" rows="3" aria-label="测试问题" placeholder="输入一句话，查看是否需要唤醒记忆…" required></textarea><div class="row"><label><input type="checkbox" id="force">跳过判断，直接检索</label><button class="primary">'+icon('search')+'测试唤醒</button></div></form><div class="example"><button>我又和她吵架了</button><button>我以前喜欢弹琴吗？</button><button>早上好</button></div></div><div id="result"></div>';
 if(state.mode){
    $('#force').checked=true;
    $('#q').placeholder='输入问题，查找有原文依据的记忆…';
    $('.example button').textContent='我周六一般去哪里练琴？';
    $('#ask button').innerHTML=icon('search')+'查找记忆';
 }
 $$('.example button').forEach(b=>b.onclick=()=>{$('#q').value=b.textContent;$('#q').focus()});
 $('#ask').onsubmit=async e=>{
 e.preventDefault();const btn=$('#ask button'),rev=revision;btn.disabled=true;$('#result').textContent=$('#force').checked?'正在查找相关记忆…':'正在判断检索范围…';
 try{
 const r=await api('search',{text:$('#q').value,force:$('#force').checked});if(rev!==revision)return;
 const hits=r.packet?.evidence||[];
 const steps=[r.search?'需要检索':'无需检索',...r.rounds.map((v,i)=>esc(v.step||('第 '+(i+1)+' 轮'))+' · '+v.candidates),r.search?'交回 '+hits.length+' 条依据':'未调用检索'];
 const body=hits.map(h=>'<div class="raw"><div class="row"><div>'+tag(h.kind,'blue')+' '+(h.historical?tag('历史','gold'):'')+' <small>'+esc(h.time)+'</small></div><button data-goto="'+h.id+'" class="jump">'+E(h.id)+' ↗</button></div><p>'+esc(h.quote)+'</p>'+(h.interpretation?'<small>归纳 · '+esc(h.interpretation)+'</small>':'')+'</div>').join('');
 $('#result').innerHTML='<div class="steps">'+steps.map(t=>'<b>'+t+'</b>').join(' → ')+'</div><div class="panel pad"><div class="row"><h2>检索结果</h2>'+(r.packet?.uncertain?tag('仅供参考，需确认','gold'):'')+'</div>'+
 (!state.mode?'<p class="muted">本地规则按词语和事件关联检索，未调用模型。</p>':'')+
 (body||'<p>'+(r.search?'没有找到足够的相关依据。':'本次未调用长期记忆。勾选「跳过判断，直接检索」可查看记录。')+'</p>')+
 '<details class="section"><summary>查看本次返回的数据</summary><p class="quote">'+esc(JSON.stringify(r,null,2))+'</p></details></div>';
 }catch(error){if(rev===revision)$('#result').textContent=error.message}finally{btn.disabled=false}
 };
}
$('#content').onclick=e=>{
 const b=e.target.closest('button');if(!b)return;
 if(b.id==='prev'||b.id==='next'){offset+=b.id==='prev'?-30:30;selected=null;render().catch(notifyError)}
 if(b.dataset.eid)detail(+b.dataset.eid).catch(notifyError);
 if(b.dataset.goto){if(location.hash==='#chat')history.replaceState(null,'',location.pathname);reset();view='events';selected=+b.dataset.goto;render().catch(notifyError)}
};
function openEditor(kind){
 editing=kind;$('#formError').textContent='';
 $('#heading').textContent={schedule:'每日整理',create:'新建空间',record:'录入原始记录',plant:'植入永固规则'}[kind];
 $('#fields').innerHTML={
 schedule:'<label for="at">本机时间</label><input type="time" id="at" required value="'+esc(state.at)+'"><p class="dialogHint">服务运行时，先将尚未归档的对话按日期补存，再整理新增原文。候选需人工确认。定时整理不会重置对话轮数。</p><label>本空间归档目录</label><small>'+esc(state.archiveDir)+'</small>',
 create:'<label for="name">空间名称</label><input id="name" required maxlength="48">',
 record:'<label for="role">记录来源</label><select id="role"><option value="user">用户</option><option value="assistant">助手</option></select><label for="text">原始内容</label><textarea id="text" rows="6" required maxlength="32000" placeholder="例如，我和小红因为买手机的事情吵架了。"></textarea><small>原文完整保留。保存后点击「立即整理」，或等定时整理。</small>',
 plant:'<label for="key">规则名称</label><input id="key" required maxlength="64" placeholder="例如，隐私"><label for="value">规则内容</label><textarea id="value" rows="5" required maxlength="1200"></textarea><small>只在当前空间生效。同名规则以最新版本为准，旧版保留。</small>'}[kind];
 const auto=kind==='record'&&!!state.mode&&!!state.cycle;
 $('#save').textContent=auto?'保存并整理':'保存';
 $('#saveOnly').hidden=!auto;
 if(auto)$('#fields small').textContent='保存并整理会把本空间待整理的原文和相关记忆发给模型。也可以先保存，稍后再整理。';
 $('#editor').showModal();$('#fields textarea, #fields input').focus();
}
$('#close').onclick=$('#cancel').onclick=()=>$('#editor').close();
$('#schedule').onclick=()=>openEditor('schedule');
$('#newspace').onclick=()=>openEditor('create');$('#add').onclick=()=>openEditor(view==='permanent'?'plant':'record');
$('#form').onsubmit=async e=>{
 e.preventDefault();const btn=$('#save');const auto=editing==='record'&&state.mode&&state.cycle&&e.submitter!==$('#saveOnly');btn.disabled=true;$('#saveOnly').disabled=true;
 try{
 const body=editing==='schedule'?{at:$('#at').value}:editing==='create'?{space:$('#name').value.trim()}:editing==='plant'?{key:$('#key').value,value:$('#value').value}:{role:$('#role').value,text:$('#text').value,nonce:crypto.randomUUID()};
 await api(editing,body);
 if(editing==='create'){space=body.space;localStorage.setItem('memorySpace',space);view='events'}
 $('#editor').close();if(editing==='schedule'){state.at=body.at;$('#schedule').textContent='每日 '+body.at+' 整理 · 设置';notice('已保存整理时间。');return}reset();if(auto)view='events';await render();
 if(auto&&!reviewing&&state.stats.pending){await doReview()}else notice(editing==='record'?'原始记录已保存，等待整理。':'已保存')
 }catch(err){if($('#editor').open)$('#formError').textContent=err.message;else notifyError(err)}finally{btn.disabled=false;$('#saveOnly').disabled=false}
};
$('#space').onchange=e=>{space=e.target.value;localStorage.setItem('memorySpace',space);$('#content').replaceChildren();changeView(view==='chat'?'chat':'events').catch(notifyError)};
$$('[data-view]').forEach(b=>b.onclick=()=>changeView(b.dataset.view).catch(notifyError));
$('#review').onclick=()=>doReview();
$('#reorganize').onclick=()=>doReview(true);
async function doReview(archive=false){
 if(reviewing)return;
 reviewing=space;
 let btn=$(archive?'#reorganize':'#review');
 $('#review').disabled=$('#reorganize').disabled=true;
 btn.textContent=archive?'正在回顾旧记忆…':'正在整理…';
 const selectedSpace=space;
 const timer=archive?setInterval(async()=>{
   try{
     const {organizing:p}=await api('progress',{space:selectedSpace});
     if(p&&reviewing===selectedSpace&&space===selectedSpace)btn.textContent='回顾旧记忆 '+p.done+' / '+p.total
   }catch{}
 },2500):null;
 try{const r=await api(archive?'reorganize':'review');reviewing=null;
 if(space===selectedSpace&&view!=='search'){await changeView(r.proposed?'drafts':view);notice(archive?'已检查 '+r.processed+' 条旧记忆，新增 '+r.proposed+' 条调整建议。':'整理了 '+r.processed+' 条原文，生成 '+r.proposed+' 条候选。')}
 else {$('#review').disabled=!state.stats.pending;notice(selectedSpace+' 的整理已完成。')}}
 catch(err){reviewing=null;notifyError(err);if(space===selectedSpace&&view!=='search')await render().catch(notifyError);else $('#review').disabled=!state.stats.pending}
 finally{clearInterval(timer);$('#reorganize').textContent='整理旧记忆';$('#reorganize').disabled=!!reviewing||state.busy}
};
const chatSpaces = new Map();
function chatSession(name){
 if(!chatSpaces.has(name))chatSpaces.set(name,{draft:'',task:null});
 return chatSpaces.get(name)
}
function chatRow(turn){
 const links=(turn.refs||[]).map(id=>'<button type="button" data-goto="'+id+'" class="jump" title="查看原文依据">'+E(id)+' ↗</button>').join(' ');
 return '<div class="turn" data-tid="'+turn.id+'"><div class="mine bubble">'+esc(turn.question)+'</div>'+
 '<div class="chatwho"><b>✦</b> DeepSeek <small>'+stamp(turn.ts)+'</small></div>'+
 '<div class="theirs bubble">'+esc(turn.answer)+'</div>'+
 (turn.refs===null?'':'<div class="sources">'+(links?'本轮检索 '+links:'本轮未找到相关记忆')+'</div>')+'</div>'
}
function scrollChat(force=false){
 const area=$('#messages');if(area&&(force||area.scrollHeight-area.scrollTop-area.clientHeight<110))area.scrollTop=area.scrollHeight
}
function showTask(s){
 if(view!=='chat'||chatSession(space)!==s||!$('#live'))return;
 const t=s.task,send=$('#sendChat');
 send.disabled=!!t&&!t.error||!$('#draft').value.trim();
 $('#review').disabled=!!reviewing||!state.stats.pending||!!t&&!t.error;
 if(!t){$('#live').replaceChildren();return}
 if(!$('#live .mine')){
  $('.welcome')?.remove();
  $('#live').innerHTML='<div class="mine bubble"></div><div class="chatwho"><b>✦</b> DeepSeek</div><div class="theirs bubble"></div><div class="chatstatus" role="status"></div>';
  $('#live .mine').textContent=t.question;
 }
 $('#live .theirs').textContent=t.answer;
 const bar=$('#live .chatstatus');
 if(t.error){
  bar.innerHTML='<span>'+esc(t.error)+'</span> <button class="jump" id="retryChat">重新发送</button>';
  $('#retryChat').onclick=()=>sendTurn(s,t.question,t.nonce);
 }else{
  bar.textContent=(t.status.includes('压缩')?t.status:t.answer?'正在回复':t.status)+' · '+Math.floor((Date.now()-t.start)/1000)+' 秒';
 }
 scrollChat()
}
async function chatView(rev){
 const name=space,s=chatSession(name);
 $('#content').innerHTML='<div class="panel chatpanel"><section id="messages" aria-label="对话记录"><div id="log">正在读取对话…</div><div id="live"></div></section>'+
 '<form id="compose"><textarea rows="2" id="draft" aria-label="发送消息" placeholder="说点什么，或者问问我记得哪些事…" maxlength="4000"></textarea>'+
 '<div class="row"><small>回车发送 · Shift + 回车换行</small><button type="submit" id="sendChat" class="primary" disabled>发送 <span aria-hidden="true">↑</span></button></div></form></div>'+
 '<div class="chatfoot">对话发往当前模型，成功后保存在本空间的原始记录中。整理并确认后可长期检索。</div>';
 const log=$('#log'),draft=$('#draft');
 draft.value=s.draft;
 draft.oninput=()=>{s.draft=draft.value;draft.style.height='auto';draft.style.height=Math.min(draft.scrollHeight,150)+'px';showTask(s)};
 draft.onkeydown=e=>{
  if(e.key==='Enter'&&!e.shiftKey&&!e.isComposing&&e.keyCode!==229){
   e.preventDefault();if(!$('#sendChat').disabled)$('#compose').requestSubmit()
  }
 };
 const history=await api('chat_history');if(rev!==revision)return;
 $('#meta').textContent=cycleText(history.cycle);
 log.innerHTML=history.turns.map(chatRow).join('');
 if(!history.turns.length&&!s.task){
  log.innerHTML='<div class="welcome"><div class="spark">✦</div><h2>今天想聊点什么？</h2><p>直接和我聊。需要回忆时，我会查找这个空间里的记忆。</p>'+
    '<div class="example"><button>你还记得我说过哪些事吗？</button><button>你知道我有哪些爱好吗？</button></div></div>';
  $$('.welcome button').forEach(b=>b.onclick=()=>{draft.value=b.textContent;draft.oninput();draft.focus()})
 }
 if(history.more){
   const prev=document.createElement('button');prev.className='jump older';prev.textContent='查看更早的消息';log.prepend(prev);
   prev.onclick=async()=>{
    prev.disabled=true;
    try{
      const data=await api('chat_history',{before:+log.querySelector('.turn').dataset.tid});
      if(rev!==revision)return;
      const m=$('#messages'),height=m.scrollHeight,top=m.scrollTop;
      prev.insertAdjacentHTML('afterend',data.turns.map(chatRow).join(''));
      if(!data.more)prev.remove();
      m.scrollTop=top+m.scrollHeight-height
    }catch(e){notifyError(e)}finally{prev.disabled=false}
   }
 }
 $('#compose').onsubmit=e=>{
  e.preventDefault();
  if(space!==name||view!=='chat'||!draft.value.trim()||s.task&&!s.task.error)return;
  const q=draft.value.trim();draft.value=s.draft='';draft.style.height='auto';draft.focus();
  sendTurn(s,q,crypto.randomUUID())
 };
 draft.oninput();scrollChat(true);draft.focus({preventScroll:true})
}
async function sendTurn(s,question,nonce){
 const name=space,task=s.task={question,nonce,answer:'',status:'正在连接模型',start:Date.now()};
 $('#live').replaceChildren();showTask(s);scrollChat(true);
 const timer=setInterval(()=>showTask(s),1000);
 try{
   const res=await fetch('/api',{method:'POST',headers,body:JSON.stringify({action:'chat',space:name,text:question,nonce})});
   if(!res.ok)throw new Error((await res.json()).error||'请求未完成');
   const reader=res.body.getReader(), decoder=new TextDecoder();let pending='',turn;
   while(true){
     const part=await reader.read();if(part.done)break;
     pending+=decoder.decode(part.value,{stream:true});
     const lines=pending.split('\n');pending=lines.pop();
     for(const line of lines){
       if(!line)continue;
       const event=JSON.parse(line);
       if(event.type==='status')task.status=event.data;
       if(event.type==='delta')task.answer+=event.data;
       if(event.type==='error')throw new Error(event.data);
       if(event.type==='done')turn=event.data
     }
     showTask(s)
   }
   if(!turn)throw new Error('连接中断，可以重新发送。');
   s.task=null;
   if(name===space&&view==='chat'&&$('#log')){
      $('#live').replaceChildren();
      if(!$('#log [data-tid="'+turn.id+'"]')){
        $('#log').insertAdjacentHTML('beforeend',chatRow(turn));
        state.stats.raw+=2;state.stats.pending+=2;
        $('#rawCount').textContent=state.stats.raw;
        $('#review').hidden=!state.cycle;$('#review').innerHTML=icon('refresh')+'立即整理（'+state.stats.pending+'）'
      }
      showTask(s);scrollChat();
      if(turn.warning)notice(turn.warning);
      refreshProgress().catch(notifyError);
   }
 }catch(e){task.error=e.message;showTask(s)}
 finally{clearInterval(timer)}
}
async function refreshProgress(){
 const rev=revision;
 if(!state?.cycle||document.hidden||reviewing||$('#editor').open)return;
 const info=await api('progress');
 if(rev!==revision||reviewing)return;
 $('#draftsCount').textContent=info.drafts;
 const changed=state.busy!==info.busy||state.stats.pending!==info.pending||state.stats.drafts!==info.drafts;
 if(view==='chat'){
   $('#meta').textContent=cycleText(info.cycle);
   if(!chatSession(space).task){
     state.stats.pending=info.pending;
     $('#review').hidden=!info.pending;
     $('#review').disabled=info.busy||!info.pending;
     $('#review').innerHTML=icon('refresh')+(info.busy?'整理中…':'立即整理（'+info.pending+'）')
   }
 }else if(changed&&view!=='search'&&!$('.pick:checked')&&!info.busy){
   await render()
 }
}
setInterval(()=>refreshProgress().catch(()=>{}),20000);
render(true).catch(notifyError);
