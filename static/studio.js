import {PCScene} from './pc-scene.js';
import {checkCompatibility} from './compatibility.js';
import {SOCKETS} from './sockets.js';
import {openCheckout, requestJSON} from './public.js';
const $=s=>document.querySelector(s),selected=new Map();
const kinds={'Процессор':'cpu','Материнская плата':'motherboard','ОЗУ':'ram','Видеокарта':'gpu','Накопитель':'storage','Блок питания':'psu','Корпус':'case','Охлаждение':'cooler'};
let catalog,active,viewer,compatibilityRequest;
const initialPart = Number(new URLSearchParams(location.search).get('part'));
const money=n=>new Intl.NumberFormat('ru-RU',{style:'currency',currency:'RUB',maximumFractionDigits:2,minimumFractionDigits:0}).format(n);
function el(tag,text,cls=''){const n=document.createElement(tag);n.textContent=text;n.className=cls;return n;}
function typeOf(c){return kinds[catalog.categories.find(k=>k.id===c.category_id)?.name];}
try{viewer=new PCScene($('#scene'),{onStatus:message=>$('#scene-status').textContent=message,onSocket:id=>{$('#slot-label').textContent=id?SOCKETS[id].label:'Наведи на сокет или выбери его ниже';}});}catch(error){$('#scene-status').textContent='WebGL недоступен. Каталог продолжает работать.';console.error(error);}
function updateScene(){if(viewer)viewer.setParts([...selected.values()].map(c=>({...c,type:typeOf(c)})),checkCompatibility([...selected.values()]).ids);}
function paint(updateModels=true){
 if(!catalog)return;
 const conflict=checkCompatibility([...selected.values()]);$('#categories').replaceChildren();
 for(const c of catalog.categories){const b=el('button',c.name+(selected.has(c.id)?' ✓':''),'category'+(active===c.id?' active':''));b.onclick=()=>{active=c.id;$('#search').value='';paint(false);};$('#categories').append(b);}
 $('#category-title').textContent=catalog.categories.find(c=>c.id===active)?.name||'Каталог';
 const terms = $('#search').value.toLowerCase().trim().split(/\s+/).filter(Boolean);
 let products = catalog.components.filter(component => {
  if (component.category_id !== active) return false;
  const search = (component.name + ' ' + JSON.stringify(component.specs_json)).toLowerCase();
  return terms.every(term => search.includes(term));
 });
 if($('#compatible-only').checked)products=products.filter(c=>{const candidate=new Map(selected);candidate.set(c.category_id,c);return !checkCompatibility([...candidate.values()]).ids.size;});
 if($('#sort').value==='price')products.sort((a,b)=>Number(a.price)-Number(b.price));if($('#sort').value==='name')products.sort((a,b)=>a.name.localeCompare(b.name));
 $('#product-count').textContent=products.length;$('#products').replaceChildren();
 for(const c of products){const chosen=selected.get(c.category_id)?.id===c.id,card=el('article','','product'+(chosen?' selected':''));const candidate=new Map(selected);candidate.set(c.category_id,c);const incompatible=checkCompatibility([...candidate.values()]).ids.has(c.id);
 if(c.image_url){
  const image=el('img','','studio-product-image');image.src=c.image_url;image.alt='';image.loading='lazy';card.append(image);
 }else if(!c.model_url&&!['case','psu'].includes(typeOf(c))){
  card.append(el('p','Изображение пока не добавлено','studio-product-placeholder'));
 }
 const title=el('h3',''),link=el('a',c.name);link.href='/catalog/'+c.id;title.append(link);
 const specs=Object.values(c.specs_json||{}).filter(value=>typeof value!=='object').join(' / ');
 card.append(title,el('p',specs),el('p',c.stock_quantity?'Доступно: '+c.stock_quantity:'Нет в наличии','stock'));
 if(c.demo)card.append(el('p','Демонстрационные данные','stock'));
 if(c.needs_review)card.append(el('p','Требуется уточнение','stock'));
 if(incompatible)card.append(el('p','Есть конфликт совместимости','conflict-note'));
 const row=el('div','','product-bottom'),b=el('button',chosen?'Убрать':'Выбрать','button secondary compact');b.disabled=!chosen&&c.stock_quantity<1;b.onclick=()=>{chosen?selected.delete(c.category_id):selected.set(c.category_id,c);paint();};row.append(el('strong',money(c.price)),b);card.append(row);$('#products').append(card);}
 if(!products.length)$('#products').append(el('p','По этим фильтрам ничего не найдено.'));
 $('#basket').replaceChildren();for(const c of selected.values()){const b=el('button',c.name+' ×');b.setAttribute('aria-label','Убрать '+c.name);b.onclick=()=>{selected.delete(c.category_id);paint();};$('#basket').append(b);}
 $('#total').textContent=money([...selected.values()].reduce((sum,c)=>sum+Number(c.price),0));$('#count').textContent='Выбрано деталей: '+selected.size;$('#selection-count').textContent=selected.size+' / '+catalog.categories.length;
 if(updateModels){updateScene();checkServer();}
}
async function checkServer(){
 compatibilityRequest?.abort();
 const controller=new AbortController();
 compatibilityRequest=controller;
 const status=$('#warnings'),button=$('#checkout-button');
 button.disabled=true;
 status.classList.remove('error');
 if(!selected.size){
  status.textContent='Выбери детали для проверки.';
  return;
 }
 status.textContent='Проверяем совместимость…';
 const component_ids=[...selected.values()].map(c=>c.id);
 try{
  const report=await requestJSON('/api/quote',{type:'config',component_ids},controller.signal);
  if(controller.signal.aborted)return;
  const errors=[...report.errors];
  if(report.out_of_stock.length)errors.push('Нет в наличии: '+report.out_of_stock.join(', '));
  const notes=[...errors,...report.checks];
  if(report.estimated_psu_w)notes.push('Расчётный ориентир для БП с запасом: '+report.estimated_psu_w+' Вт.');
  status.textContent=notes.join(' ')||'По имеющимся характеристикам конфликтов не найдено.';
  status.classList.toggle('error',!!errors.length);
  button.disabled=!!errors.length;
  $('#checkout-hint').textContent=errors.length?'Измените состав для оформления':'Состав и цену можно проверить перед отправкой';
 }catch(error){
  if(controller.signal.aborted)return;
  status.textContent=error.message;
  status.classList.add('error');
  button.disabled=false; // Checkout asks the server again and never submits without a quote.
 }
}
async function load(){
 try{
  const r=await fetch('/api/catalog');
  if(!r.ok)throw Error('Каталог недоступен');
  catalog=await r.json();
  if(!active){
   const item=catalog.components.find(c=>c.id===initialPart&&c.stock_quantity>0);
   if(item)selected.set(item.category_id,item);
   active=item?.category_id||catalog.categories.find(c=>kinds[c.name]==='motherboard')?.id||catalog.categories[0]?.id;
  }
  $('#retry-catalog').hidden=true;
  paint();
 }catch(error){
  $('#products').textContent=error.message;
  $('#retry-catalog').hidden=false;
 }
}
for(const id of ['search','compatible-only','sort'])$('#'+id).addEventListener(id==='search'?'input':'change',()=>paint(false));
$('#retry-catalog').onclick=load;$('#retry-models').onclick=updateScene;
$('#reset').onclick=()=>viewer?.reset();
for(const [id,key]of [['explode','expanded'],['show-case','caseVisible'],['show-slots','slotsVisible']])$('#'+id).onclick=()=>{if(!viewer)return;viewer[key]=!viewer[key];$('#'+id).setAttribute('aria-pressed',String(viewer[key]));if(id==='show-case')$('#'+id).textContent=viewer[key]?'Корпус виден':'Корпус скрыт';viewer.place();};
for(const [id,socket]of Object.entries(SOCKETS)){const b=el('button',socket.label);b.onmouseenter=()=>viewer?.setHighlight(id);b.onmouseleave=()=>viewer?.setHighlight(null);b.onfocus=()=>viewer?.setHighlight(id);b.onblur=()=>viewer?.setHighlight(null);b.onclick=()=>{if(!catalog)return;if(socket.type==='ram'&&viewer){viewer.ramSocket=id;viewer.place();}active=catalog.categories.find(c=>kinds[c.name]===socket.type)?.id;paint(false);};$('#slot-buttons').append(b);}
$('#checkout-button').onclick=()=>{openCheckout({type:'config',component_ids:[...selected.values()].map(c=>c.id)});};
load();
