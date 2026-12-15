"""Versioned, script-free final card theme and trusted pagination program."""
from __future__ import annotations

TEMPLATE_VERSION = "insight-social-html-1"
CSS = """
*{box-sizing:border-box}html,body{margin:0;padding:0}body{background:#e9eef3;color:#243449;font-family:InsightCard,sans-serif}
main{width:1080px;margin:0 auto}.card{position:relative;width:1080px;height:1440px;padding:54px 72px 40px;background:#f7f9fc;border-top:14px solid #2868b4;display:flex;flex-direction:column;margin:0 0 24px;overflow:visible}
.card-header{flex:none;padding-bottom:26px}.page-label{font-size:22px;line-height:32px;letter-spacing:2px;color:#627993}.card-title{font-size:28px;line-height:42px;font-weight:400;margin:20px 0 0;overflow-wrap:anywhere}
.card-content{flex:1;min-height:0;font-size:34px;line-height:1.6;overflow:visible;overflow-wrap:anywhere;word-break:normal;display:flow-root}
.card-content>*:first-child{margin-top:0}.card-content>*:last-child{margin-bottom:0}h1,h2{font-size:48px;line-height:1.42;margin:28px 0 24px}h3,h4,h5,h6{font-size:40px;line-height:1.45;margin:24px 0 18px}p{margin:0 0 24px}strong,b{font-weight:700}a{color:#2868b4;text-decoration:underline}ul,ol{padding-left:48px;margin:0 0 24px}li{padding-left:4px;margin:0 0 14px}li.continued{list-style:none}blockquote{margin:0 0 24px;padding:14px 24px;border-left:6px solid #8fa6be;background:#eaf0f6}pre{white-space:pre-wrap;margin:0 0 24px;padding:20px;background:#eaf0f6;font-family:InsightCard,monospace;font-size:29px}code{font-family:InsightCard,monospace;background:#eaf0f6}img{display:block;max-width:100%;max-height:850px;width:auto;height:auto;object-fit:contain;margin:18px auto}table{table-layout:fixed;border-collapse:collapse;width:100%;margin:0 0 24px;font-size:29px;line-height:1.55}td,th{border:2px solid #cbd7e4;padding:12px;vertical-align:top;overflow-wrap:anywhere}th{background:#e7eef6;text-align:left}hr{border:0;border-top:2px solid #cbd7e4;margin:24px 0}.card-footer{flex:none;margin-top:28px;padding-top:20px;border-top:2px solid #cfdae7;font-size:22px;line-height:32px;color:#637993}
@media print{body{background:white}.card{break-after:page;margin:0}}
"""

# Only this program executes, in an offline browser. It never appears in output.
PAGINATE = r"""async ({title, body, maxPages, budgetMs}) => {
 const deadline=performance.now()+budgetMs;
 const check=()=>{if(performance.now()>deadline)throw Error('分页超过时间预算，请缩短内容。')};
 const root=document.querySelector('main');
 const source=document.createElement('div');source.innerHTML=body;
 await Promise.all([...source.querySelectorAll('img')].map(i=>i.decode()));
 for(const list of source.querySelectorAll('ol')){let index=Number(list.getAttribute('start')||1);for(const li of list.children)li.value=index++;}
 const pages=[];let content;
 function newPage(){check();if(pages.length>=maxPages)throw Error('分页超过80张，请拆分文章。');
  const card=document.createElement('section');card.className='card';
  card.innerHTML='<header class="card-header"><div class="page-label">产品洞察  /  00 — 00</div><h1 class="card-title"></h1></header><div class="card-content"></div><footer class="card-footer">依据公开资料整理，来源见配套稿件</footer>';
  card.querySelector('.card-title').textContent=title;root.append(card);pages.push(card);content=card.querySelector('.card-content');
  if(content.clientHeight<600)throw Error('稿件标题过长，请缩短标题后导出。');
 }
 function fits(){check();const box=content.getBoundingClientRect();return [...content.children].every(e=>{const r=e.getBoundingClientRect();return r.bottom<=box.bottom+0.5&&r.right<=box.right+0.5})&&content.scrollHeight<=content.clientHeight+1&&content.scrollWidth<=content.clientWidth+1;}
 function leaves(node){const out=[];const walk=n=>{if(n.nodeType===3){let offset=0;for(const part of new Intl.Segmenter('zh',{granularity:'grapheme'}).segment(n.data)){const end=part.index+part.segment.length;out.push({node:n,start:offset,end});offset=end;}}
  else if(n.nodeType===1&&['IMG','BR','HR'].includes(n.tagName)){out.push({node:n,atomic:true});}else for(const c of n.childNodes)walk(c);};walk(node);return out;}
 function slice(node,tokens,start,end){
  const positions=new Map();tokens.forEach((t,i)=>{const p=positions.get(t.node);if(p)p.last=i;else positions.set(t.node,{first:i,last:i});});
  function copy(n){const p=positions.get(n);if(p){if(p.last<start||p.first>=end)return null;if(n.nodeType===3){const a=tokens[Math.max(start,p.first)].start,b=tokens[Math.min(end-1,p.last)].end;return document.createTextNode(n.data.slice(a,b));}return n.cloneNode(true);}
   const clone=n.cloneNode(false);for(const child of n.childNodes){const fragment=copy(child);if(fragment)clone.append(fragment);}
   return clone.childNodes.length||['TD','TH'].includes(n.tagName)?clone:null;
  }
  return copy(node)||node.cloneNode(false);
 }
 function append(unit){check();content.append(unit);if(fits())return;const fullHeight=unit.getBoundingClientRect().height;unit.remove();
  if(content.childNodes.length&&fullHeight<=content.clientHeight){newPage();content.append(unit);if(fits())return;unit.remove();}
  // A single image can shrink proportionally; no resource is discarded.
  for(const image of unit.querySelectorAll('img'))image.style.maxHeight=Math.max(120,content.clientHeight-80)+'px';
  if(unit.tagName==='IMG')unit.style.maxHeight=Math.max(120,content.clientHeight-40)+'px';
  content.append(unit);if(fits())return;unit.remove();
  const tokens=leaves(unit);if(!tokens.length)throw Error('内容块无法放入卡片，请简化结构。');
  let start=0;
  while(start<tokens.length){check();let lo=start+1,hi=tokens.length,best=start;
   while(lo<=hi){const mid=Math.floor((lo+hi)/2),candidate=slice(unit,tokens,start,mid);content.append(candidate);const ok=fits();candidate.remove();if(ok){best=mid;lo=mid+1}else hi=mid-1;}
   if(best===start){if(content.childNodes.length){newPage();continue;}throw Error('内容块无法安全分页，请缩短表格单元格或简化嵌套。');}
   const fragment=slice(unit,tokens,start,best);if(start){fragment.dataset.continued='true';if(fragment.matches('ol,ul'))fragment.querySelector('li')?.classList.add('continued');}
   content.append(fragment);if(!fits())throw Error('分页校验失败，请简化内容。');start=best;if(start<tokens.length)newPage();
  }
 }
 function visit(node){check();if(node.nodeType===3){if(node.textContent.trim()){const p=document.createElement('p');p.textContent=node.textContent;append(p);}return;}
  if(node.nodeType!==1)return;
  if(node.matches('section,div')){for(const c of [...node.childNodes])visit(c);return;}
  if(node.matches('h2,h3')&&content.childNodes.length)newPage();
  if(node.matches('ul,ol')){let index=Number(node.getAttribute('start')||1);for(const child of [...node.children]){const list=node.cloneNode(false);if(node.tagName==='OL')list.start=index++;list.append(child.cloneNode(true));append(list);}return;}
  if(node.tagName==='TABLE'){
   // Keep a table intact on this card or a fresh one before considering splits.
   content.append(node);if(fits())return;node.remove();
   if(content.childNodes.length){const previous=content;newPage();content.append(node);if(fits())return;
    // A genuinely oversized table can still use the previous card's remaining
    // space when rows are split. Discard only this empty measurement card.
    node.remove();pages.pop().remove();content=previous;
   }
   if([...node.querySelectorAll('[rowspan]')].some(c=>Number(c.getAttribute('rowspan'))>1))throw Error('跨页表格含跨行合并单元格，请取消跨行合并后重试。');
   for(const row of [...node.querySelectorAll('tr')]){const table=node.cloneNode(false),group=document.createElement(row.parentElement.tagName==='THEAD'?'thead':'tbody');group.append(row.cloneNode(true));table.append(group);append(table);}return;
  }
  append(node.cloneNode(true));
 }
 const originalText=source.textContent.replace(/\s/g,'');
 newPage();for(const node of [...source.childNodes])visit(node);
 if(pages.map(p=>p.querySelector('.card-content').textContent).join('').replace(/\s/g,'')!==originalText)throw Error('分页文字完整性校验失败，请简化内容。');
 pages.forEach((p,i)=>{p.dataset.page=String(i+1);p.querySelector('.page-label').textContent=`产品洞察  /  ${String(i+1).padStart(2,'0')} — ${String(pages.length).padStart(2,'0')}`});
 return {html:root.innerHTML,count:pages.length};
}"""

VERIFY = """() => [...document.querySelectorAll('.card')].map(card => {
const c=card.querySelector('.card-content'), b=c.getBoundingClientRect();
return {width:card.offsetWidth,height:card.offsetHeight,overflow:c.scrollHeight>c.clientHeight+1||c.scrollWidth>c.clientWidth+1||[...c.children].some(n=>n.getBoundingClientRect().bottom>b.bottom+0.5),images:[...c.querySelectorAll('img')].every(i=>i.complete&&i.naturalWidth>0)};
})"""
