const root = document.querySelector('#app');
const dialog = document.querySelector('#dialog');
const roles = {worker:'Рабочий',foreman:'Бригадир',chief:'Главный бригадир'};
const weekdays = ['Вс','Пн','Вт','Ср','Чт','Пт','Сб'];
const states = {open:'Рабочий день',closed:'Нерабочий день',pending:'Ждёт решения',past:'Прошедший день'};
const state = {token:'', me:null, dates:[], week:0, selected:null, page:'calendar', capacity:10,
  roster:null, rosterRequested:false, foremen:[], report:null, reportDate:null, delivery:{}, subscribers:[], links:null,
  phoneLinks:[], editShift:false, phoneLinkPending:false, team:[], inbox:null, personalInbox:null, invite:'', move:null, busy:false, editForeman:null, deliveryChecked:null};
let toastTimer;
let deliveryTimer;
const esc = value => String(value ?? '').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const d = date => new Date(date+'T12:00:00Z');
const fmt = (date, options) => new Intl.DateTimeFormat('ru-RU',{timeZone:'UTC',...options}).format(d(date));
const short = date => fmt(date,{day:'2-digit',month:'2-digit'});
const full = date => fmt(date,{weekday:'long',day:'numeric',month:'long'});
const number = v => new Intl.NumberFormat('ru-RU',{maximumFractionDigits:2}).format(Number(v));
const action = (label,name,cls='',attrs='') => `<button class="btn ${cls}" data-action="${name}" ${attrs}>${esc(label)}</button>`;
const dot = state => `<span aria-hidden="true" class="dot ${state}"></span>`;
const badge = (text,status='') => `<span class="badge ${status}">${esc(text)}</span>`;

async function api(url, method='GET', body) {
  const headers = state.token ? {Authorization:'Bearer '+state.token} : {};
  if(body!==undefined)headers['Content-Type']='application/json';
  const repeatable=method==='GET'||(method==='POST'&&url==='/bootstrap');
  const attempts=repeatable?2:1;
  for(let attempt=0;attempt<attempts;attempt++){
    const controller=new AbortController();
    const timeout=setTimeout(()=>controller.abort(),url==='/my-production-report'?70000:25000);
    let response,data,transportError;
    try {
      response=await fetch('/api'+url,{method,headers,signal:controller.signal,
        body:body===undefined?undefined:JSON.stringify(body)});
      try {data=await response.json();}
      catch {transportError=new Error('Сервер временно не отвечает. Повторите загрузку. Если адрес изменился, откройте миниапп заново через меню бота.');}
    } catch {
      transportError=new Error('Нет связи с сервером. Повторите загрузку. Если ошибка сохраняется, откройте миниапп заново через меню бота.');
    } finally {clearTimeout(timeout);}
    const temporary=transportError||[502,503,504].includes(response?.status);
    if(temporary&&attempt+1<attempts){await new Promise(resolve=>setTimeout(resolve,750));continue;}
    if(transportError)throw transportError;
    if(!response.ok)throw new Error(typeof data.detail==='string'?data.detail:'Проверьте введённые данные');
    return data;
  }
}
function toast(text, error=false) {
  const node=document.querySelector('#toast');node.textContent=text;node.className=error?'error':'';
  clearTimeout(toastTimer);toastTimer=setTimeout(()=>{node.textContent=''},4400);
}
function ask(title,text,yes) {
  dialog.innerHTML=`<h2>${esc(title)}</h2><p class="muted">${esc(text)}</p><form method="dialog" class="actions">
    <button class="btn primary" value="yes">${esc(yes)}</button><button class="btn" value="no" autofocus>Назад</button></form>`;
  dialog.returnValue='no';dialog.showModal();
  return new Promise(resolve=>dialog.addEventListener('close',()=>resolve(dialog.returnValue==='yes'),{once:true}));
}
const isChief=()=>state.me?.profile?.role==='chief';
const hasRoster=day=>isChief() || (state.me.profile.role==='foreman' && day.foreman_id===state.me.profile.id);
const today=()=>state.me.today;
const dayState=day=>day.past?'past':day.state;
const selected=()=>state.dates.find(day=>day.date===state.selected);
const shortName=name=>{const parts=name.trim().split(/\s+/);return parts[0]+(parts[1]?' '+parts[1][0]+'.':'');};
const initials=name=>name.split(/\s+/).slice(0,2).map(part=>part[0]).join('');
async function loadCalendar() {
  const {dates,capacity}=await api('/calendar');
  state.dates=dates;state.capacity=capacity;
  if(!state.selected || !dates.some(day=>day.date===state.selected))state.selected=today();
}
async function loadRoster() {
  const day=selected();state.roster=null;
  if(day && state.rosterRequested && hasRoster(day))state.roster=await api('/shifts/'+day.date+'/roster');
}
async function loadPage() {
  if(['calendar','mine'].includes(state.page)) {
    await Promise.all([loadCalendar(),isChief()&&!state.foremen.length?api('/foremen').then(rows=>{state.foremen=rows;}):Promise.resolve()]);
    if(state.page==='calendar')await loadRoster();
  }
  if(state.page==='team' && isChief()){
    state.confirmDay=state.confirmDay||new Date(d(today()).getTime()+86400000).toISOString().slice(0,10);
    [state.team,state.teamConfirmations]=await Promise.all([api('/team'),api('/team-confirmations?day='+state.confirmDay)]);
  }
  state.confirmations=await api('/my-confirmations');
  if(state.page==='profile')state.phoneLinks=await api('/phone-links');
  render();
}
async function loadMe() {
  state.me=await api('/me');
  if(state.me.profile)await loadPage();
  else render();
}
async function demo(role) {
  const session=await api(role==='guest'?'/demo/guest':'/demo/session/'+role,'POST');
  state.token=session.token;
  state.dwLinks=null;state.dwTenant=null;state.dwCandidates=[];state.personalReportResult='';state.page='calendar';state.move=null;state.links=null;state.reportDate=null;state.invite='';state.editForeman=null;state.personalInbox=null;
  await loadMe();
}
function shell(content) {
  const me=state.me.profile;
  const nav=[['calendar','▦','График'],['mine','◷','Мои смены']];
  if(me.role==='chief')nav.push(['team','♙','Команда']);
  nav.push(['profile','○','Профиль']);
  return `<div class="shell">
    <header class="app-header ${state.page!=='calendar'||state.dwLinks?'has-back':' '}">
      ${state.page!=='calendar'||state.dwLinks?'<button class="btn app-back" data-action="app-back" aria-label="Назад">←</button>':''}
      <div class="brand"><span class="mark" aria-hidden="true">◈</span> Винолог</div>
      <button class="header-profile" data-action="navigate" data-page="profile" aria-label="Открыть профиль ${esc(shortName(me.full_name))}"><span class="avatar" aria-hidden="true">${esc(initials(me.full_name))}</span><span><b>${esc(shortName(me.full_name))}</b><small>${esc(roles[me.role])}</small></span></button>
      ${state.me.demo?`<label class="demo-control" for="demo-role">Тестовая роль<select id="demo-role" aria-label="Демонстрационная роль">${Object.entries(roles).map(([key,title])=>`<option value="${key}" ${key===me.role?'selected':''}>${title}</option>`).join('')}<option value="guest">Регистрация рабочего</option></select></label>`:''}
    </header>
    <main class="main">${confirmationCards()}${content}</main>
    <nav class="nav" aria-label="Разделы">${nav.map(([key,icon,title])=>`<button data-action="navigate" data-page="${key}" ${key===state.page?'aria-current="page"':''}><span class="nav-icon" aria-hidden="true">${icon}</span><span class="nav-label">${title}</span></button>`).join('')}</nav>
  </div>`;
}
function hero(title,subtitle,tag='УЧАСТОК · ТАБАЧНОЕ') {
  return `<section class="hero"><span class="hero-date">${esc(fmt(today(),{day:'numeric',month:'long'}))} · МСК</span><span class="kicker">${esc(tag)}</span><h1>${esc(title)}</h1>${subtitle?`<p>${esc(subtitle)}</p>`:''}</section>`;
}
function calendarView() {
  const days=state.dates.slice(state.week*7,state.week*7+7);
  const day=selected();
  if(!days.length || !day)return '<div class="card">График пока недоступен.</div>';
  const open=days.filter(x=>x.state==='open'&&!x.past).length;
  const count=days.reduce((acc,x)=>acc+x.count,0);
  const pending=days.filter(x=>x.state==='pending'&&!x.past).length;
  return hero('График смен','')+
    `<div class="summary"><div><strong>${open}</strong><span>Рабочих дней</span></div><div><strong>${count}</strong><span>Записей за неделю</span></div><div><strong>${pending}</strong><span>Ждут решения</span></div></div>
    <section class="card"><div class="section-head"><div><h2>Календарь</h2><p class="muted">${short(days[0].date)} — ${short(days.at(-1).date)}</p></div>
    <div class="segment" aria-label="Неделя">${['Эта неделя','Следующая'].map((text,index)=>`<button data-action="week" data-index="${index}" aria-pressed="${index===state.week}">${text}</button>`).join('')}</div></div>
    ${state.move?`<div class="notice warn">Выберите новую рабочую дату для записи с ${short(state.move)}. ${action('Отменить перенос','stop-move','quiet')}</div>`:''}
    <div class="days">${days.map(x=>{
      const booking=x.mine==='booked'?'Вы записаны':x.mine==='queued'?'В очереди':'';
      const detail=booking||(x.state==='open'&&!x.past?`Занято ${x.count} из ${state.capacity}`:'');
      return `<button class="day" data-action="select-day" data-date="${x.date}" aria-label="${esc([full(x.date),states[dayState(x)],detail].filter(Boolean).join(', '))}" aria-pressed="${day.date===x.date}">
        <span class="weekday">${weekdays[d(x.date).getUTCDay()]}</span><strong>${d(x.date).getUTCDate()}</strong>
        <span class="day-status">${dot(dayState(x))}${!x.past&&x.state==='open'?`<small>${x.count}/${state.capacity}</small>`:''}</span>
        ${booking?`<span class="day-booking" aria-hidden="true">${x.mine==='booked'?'✓':'◷'}</span>`:''}
      </button>`;
    }).join('')}</div></section>
    <div class="split">${shiftCard(day)}${weatherCard(day)}</div>${rosterCard(day)}`;
}
function shiftCard(day) {
  let buttons='';
  if(!day.past && state.move && day.bookable && day.state==='open' && state.move!==day.date && !day.mine && day.count<state.capacity)
    buttons+=action('Перенести запись сюда','move-commit','primary');
  if(!state.move && day.state==='open' && day.bookable && (!day.mine || (day.mine==='queued'&&day.count<state.capacity)))
    buttons+=action(day.count>=state.capacity?'В очередь на полевые работы':'Записаться на полевые работы','book','primary');
  if(!day.past && day.mine) {
    buttons+=action(day.mine==='queued'?'Покинуть очередь':'Отменить запись','cancel','danger');
  }
  if(isChief()&&!day.past) {
    if(day.state!=='open')buttons+=action('Подтвердить рабочий день','open','primary');
    if(day.state!=='closed')buttons+=action('Сделать нерабочим','close','danger');
    if(day.state==='open'&&day.booking_cutoff_closed)buttons+=action('Открыть запись после 20:00','booking-reopen','primary');
  }
  const assignment=foremanAssignment(day);
  return `<section class="card shift-focus"><div class="section-head"><div><h2>Смена</h2><p class="muted">${esc(full(day.date))}</p></div>${badge(states[dayState(day)],dayState(day))}</div>
    <strong>${day.count} из ${state.capacity} мест в поле</strong>
    <div class="progress" role="progressbar" aria-label="Занято мест" aria-valuenow="${day.count}" aria-valuemin="0" aria-valuemax="${state.capacity}"><span style="width:${day.count/state.capacity*100}%"></span></div>
    ${day.mine?badge(day.mine==='booked'?'Вы записаны на полевые работы':'Вы в очереди на полевые работы',day.mine==='booked'?'open':'pending'):''}
    ${day.state==='open'&&day.booking_cutoff_closed?'<p class="notice warn">Запись на завтра закрыта в 20:00 МСК. Повторно открыть её может главный бригадир. Существующие записи сохранены.</p>':''}
    ${shiftDetails(day)}${assignment}${buttons?`<div class="actions">${buttons}</div>`:''}
    ${!day.past&&day.state==='open'?'<p class="hint">Если ваши планы изменились, отмените запись, чтобы другой сотрудник мог занять место.</p>':''}</section>`;
}
function shiftDetails(day) {
  const info=day.details||{};
  if(day.can_edit_details&&state.editShift)return `<form id="shift-details" class="shift-details">
    <h3>Комментарий бригадира</h3>
    <label class="field">Место сбора<input name="meeting_place" maxlength="300" value="${esc(info.meeting_place||'')}" placeholder="Адрес или ориентир"></label>
    <label class="field">Время сбора (МСК)<input type="time" name="meeting_time" value="${esc(info.meeting_time||'')}"></label>
    <label class="field">Что будем делать<textarea name="work_comment" rows="4" maxlength="3000" placeholder="Задачи, участок, что взять с собой">${esc(info.work_comment||'')}</textarea></label>
    <div class="actions"><button class="btn primary" type="submit">Сохранить</button>${action('Отмена','details-cancel','quiet','type="button"')}</div></form>`;
  return `<div class="shift-details"><h3>Сбор и работа</h3>
    <dl><div><dt>Место сбора</dt><dd>${esc(info.meeting_place||'Бригадир пока не указал')}</dd></div>
    <div><dt>Время сбора</dt><dd>${info.meeting_time?esc(info.meeting_time)+' МСК':'Бригадир пока не указал'}</dd></div></dl>
    <p class="shift-comment">${esc(info.work_comment||'Комментарий о работе пока не добавлен.')}</p>
    ${day.can_edit_details?action('Добавить / изменить комментарий','details-edit','quiet'):''}</div>`;
}
function foremanAssignment(day) {
  const editable=isChief()&&!day.past&&day.state==='open';
  const name=day.foreman_id===state.me.profile.id?'Вы · '+state.me.profile.full_name:day.foreman;
  if(!editable)return name?`<p class="muted">Бригадир · ${esc(name)}</p>`:'';
  if(state.editForeman===day.date) {
    const options=state.foremen.map(p=>`<option value="${p.id}" ${day.foreman_id===p.id?'selected':''}>${esc(p.full_name)}${p.id===state.me.profile.id?' (я)':''}</option>`).join('');
    return `<label class="field">Ответственный бригадир<select id="shift-foreman" aria-describedby="foreman-help"><option value="">Не назначен</option>${options}</select></label>
      <p id="foreman-help" class="muted">Выберите бригадира для этой смены. Для работы в поле нужна отдельная запись.</p>
      <div class="actions">${action('Закрыть выбор','foreman-cancel','quiet')}</div>`;
  }
  return `<div class="list-row foreman-summary"><div><strong>Ответственный бригадир</strong><small>${esc(name||'Не назначен')}</small></div>
    ${action(name?'Изменить':'Назначить','foreman-edit','quiet')}</div>`;
}
function weatherCard(day) {
  const f=day.forecast;
  const cells=f?[
    ['Температура',number(f.temperature)+' °C'],['Порывы ветра',number(f.gust)+' м/с'],
    ['Дождь утром',number(f.rain_morning)+' мм'],['Дождь днём',number(f.rain_day)+' мм']
  ]:[];
  return `<section class="card"><div class="section-head"><div><h2>Прогноз погоды</h2><p class="muted">09:00–17:00 МСК</p></div>${isChief()?action('Обновить','weather','quiet'):''}</div>
  ${f?`<div class="weather-grid">${cells.map(([k,v])=>`<div class="metric"><b>${esc(v)}</b><span>${k}</span></div>`).join('')}</div>`:'<p class="muted">Для выбранной даты прогноза пока нет.</p>'}
  ${f&&isChief()?`<div class="notice ${f.working?'':'warn'}">Рекомендация: ${f.working?(f.late?'рабочий день с возможным поздним выездом':'рабочий день'):'нерабочий день'}${f.reasons.length?' · '+esc(f.reasons.join(', ')):''}</div>`:''}
  ${f?.warnings?.length?`<div class="notice warn">${esc(f.warnings.join(', '))}</div>`:''}</section>`;
}
function detailList(fields) {
  return `<dl class="details">${fields.map(([label,value])=>`<div><dt>${esc(label)}</dt><dd>${esc(value||'—')}</dd></div>`).join('')}</dl>`;
}
function rosterCard(day) {
  if(!hasRoster(day))return '';
  if(!state.roster)return `<section class="card"><div class="section-head"><h2>Состав смены</h2>${action('Показать состав','roster-show','quiet')}</div></section>`;
  const r=state.roster;
  return `<section class="card" style="margin-top:13px"><div class="section-head"><h2>Состав смены</h2>${badge(r.people.length+' чел.')}</div>
  ${!r.available?'<p class="notice warn">Назначения из Винолога пока недоступны.</p>':''}
  ${r.people.length?`<ul class="record-list">${r.people.map(person=>`<li><h3>${esc(person.full_name)}</h3>
    ${person.assignments.length?person.assignments.map(a=>detailList([['Наряд',a.order_number],['Клетка',a.cell],['Кликер',a.clicker_id]])).join(''):'<p class="muted">Наряд пока не назначен.</p>'}
  </li>`).join('')}</ul>`:'<p class="muted">Записей пока нет.</p>'}</section>`;
}
function mineView() {
  const uid=state.me.profile.id;
  const items=state.dates.filter(day=>day.mine||day.foreman_id===uid);
  return hero('Мои смены','Ваши записи и назначения на ближайшие две недели.')+
  `<section class="card" style="margin-top:13px"><div class="list">${items.map(day=>{
    const duties=[];
    if(day.foreman_id===uid)duties.push('Ответственный бригадир');
    if(day.mine==='booked')duties.push('Записаны на полевые работы');
    if(day.mine==='queued')duties.push('В очереди на полевые работы');
    return `<div class="list-row"><div><strong>${esc(full(day.date))}</strong>${duties.map(duty=>`<small>${duty}</small>`).join('')}</div>${action('Открыть','mine-day','',`data-date="${day.date}"`)}</div>`;
  }).join('')||'<p class="muted">Смен пока нет. Выберите дату в графике.</p>'}</div></section>`;
}
function linksView() {
  if(!state.links)return '';
  const links=state.links;
  return `<div class="notice">${links.telegram||links.max?'Отправьте получателю персональную ссылку.':'Код для проверки: '+esc(links.code)}
    <div class="actions">${['telegram','max'].filter(key=>links[key]).map(key=>`<a class="btn" href="${esc(links[key])}" target="_blank" rel="noopener">${key==='telegram'?'Telegram':'MAX'}</a>`).join('')}
    ${action('Скопировать','copy-link')}
    ${state.me.demo&&links.kind==='invite'?`<a class="btn" target="_blank" rel="noopener" href="?demo_invite=${encodeURIComponent(links.code)}">Открыть тестовое приглашение</a>`:''}
    ${state.me.demo&&links.kind==='subscription'?action('Подключить тестового заказчика','demo-client','primary'):''}</div></div>`;
}
const confirmationLabels={pending:'Ожидает подтверждения',confirmed:'Подтвердил',declined:'Отказался',cancelled:'Отменил запись',not_requested:'Запрос ещё не отправлен'};
function confirmationCards(){
  return (state.confirmations||[]).map(c=>`<section class="card" style="margin-bottom:12px"><h2>Выход ${esc(short(c.day))}</h2><p>${esc(confirmationLabels[c.status])}</p>${c.status==='pending'?`<p class="muted">Подтвердите, что выйдете на смену. При отказе запись отменяется.</p><div class="actions">${action('Выйду','confirm-shift','primary',`data-day="${c.day}" data-answer="confirmed"`)}${action('Не выйду','confirm-shift','danger',`data-day="${c.day}" data-answer="declined"`)}</div>`:''}</section>`).join('');
}
function teamConfirmationView(){
  const rows=state.teamConfirmations?.people||[];
  return `<section class="card" style="margin-bottom:16px"><h2>Подтверждение выхода</h2><p class="muted">Ежедневно в 18:00 МСК запрашиваем подтверждение на завтра.</p><form id="confirmation-day"><label class="field">Дата смены<input name="day" type="date" required value="${esc(state.confirmDay||today())}"></label><button class="btn">Показать статусы</button></form><p>${['confirmed','pending','declined'].map(status=>esc(confirmationLabels[status])+': '+rows.filter(p=>p.status===status).length).join(' · ')}</p><div class="list">${rows.map(p=>`<div class="list-row"><div><strong>${esc(p.full_name)}</strong><small>${esc(confirmationLabels[p.status])}${p.reachable===false?' · Нет личного чата с ботом':''}</small></div></div>`).join('')||'<p class="muted">На эту смену никто не записан.</p>'}</div><p class="muted">Временная кнопка для проверки рассылки в любое время. Повтор не создаёт дублей.</p>${action('Запросить подтверждения сейчас','request-confirmations','primary')}</section>`;
}
function teamView() {
  if(state.dwLinks)return dwLinksView();
  return hero('Команда','Участники, роли и приглашения в бригаду.')+teamConfirmationView()+
  `<section class="card" style="margin-bottom:16px"><div class="section-head"><h2>Участники команды</h2>${action('Обновить','team-refresh','quiet')}</div>
  <p class="muted">Главный бригадир может повышать участников. Новый главный бригадир также сможет управлять ролями команды.</p><label class="field">Найти работника<input id="team-search" type="search" placeholder="Имя работника"></label>
  <div class="list">${state.team.map(p=>`<div class="list-row" data-team-search="${esc(p.full_name.toLowerCase())}"><div><strong>${esc(p.full_name)}${p.id===state.me.profile.id?' (вы)':''}</strong><small>${roles[p.role]} · № ${p.id}</small></div>
  <div class="actions">${action('Привязки к DW','dw-open','quiet',`data-id="${p.id}"`)}${p.role==='worker'?action('Сделать бригадиром','team-role','quiet',`data-id="${p.id}" data-role="foreman"`):''}
  ${p.role!=='chief'?action('Сделать главным','team-role','quiet',`data-id="${p.id}" data-role="chief"`):''}</div></div>`).join('')||'<p class="muted">Участников пока нет.</p>'}</div></section>`+
  `<div><section class="card"><h2>Пригласить бригадира</h2><label class="field">Роль<select id="invite-role"><option value="foreman">Бригадир</option><option value="chief">Главный бригадир</option></select></label>${action('Создать приглашение','invite','primary')}${state.links?.kind==='invite'?linksView():''}</section>
</div>`;
}
function dwLinksView() {
  const links=state.dwLinks;
  const winery=links.wineries.find(w=>w.tenant_id===state.dwTenant);
  let content=hero(links.profile.full_name,'Привязки к DW')+action('Назад к команде','dw-close','quiet');
  if(!winery)return content+links.wineries.map(w=>`<section class="card" style="margin-top:12px"><h2>${esc(w.tenant_name)}</h2><p>${w.dw_person_id?esc(w.full_name||'Сотрудник DW')+' · ID '+esc(w.dw_person_id):'Не привязан'}</p>${action(w.dw_person_id?'Заменить кликер':'Выбрать кликер','dw-pick','primary',`data-tenant="${esc(w.tenant_id)}"`)}</section>`).join('')+'<p class="muted">Для каждой винодельни — отдельный выбор.</p>';
  const people=(state.dwCandidates||[]).filter(p=>p.tenant_id===winery.tenant_id);
  return content+`<section class="card" style="margin-top:12px"><h2>${esc(winery.tenant_name)}</h2>${action('К винодельням','dw-wineries','quiet')}<form id="dw-load"><label class="field">Дата работ<input type="date" name="day" required max="${today()}" value="${esc(state.dwDay||today())}"></label><button class="btn">Загрузить сотрудников DW</button></form><label class="field">Имя или номер кликера<input id="dw-search" type="search" placeholder="Поиск по имени или ID"></label><div class="list">${people.map(p=>`<div class="list-row" data-dw-search="${esc((p.full_name+' '+p.dw_person_id).toLowerCase())}"><div><strong>${esc(p.full_name)}</strong><small>ID DW: ${esc(p.dw_person_id)} · ${number(p.hectares)} га${p.linked_profile?' · Привязан: '+esc(p.linked_profile.full_name):''}</small></div>${action('Выбрать','dw-save','primary',`data-person="${esc(p.dw_person_id)}" ${p.linked_profile&&p.linked_profile.id!==links.profile.id?'disabled':''}`)}</div>`).join('')||'<p class="muted">Загрузите табель за день, когда работал сотрудник. Если строк нет, выберите другую дату.</p>'}</div></section>`;
}
function profileView() {
  return hero('Профиль',state.me.profile.full_name+' · '+roles[state.me.profile.role])+
    `<section class="card"><h2>Моя выработка</h2><p class="muted">Отчёт придёт вам в личный чат с ботом. Доступна только выработка привязанных к вам кликеров.</p><form id="my-production-report"><label class="field">Дата<input name="day" type="date" required max="${today()}" value="${esc(state.personalReportDay||today())}"></label><button class="btn primary">Отправить себе отчёт</button></form>${state.personalReportResult?`<p role="status">${esc(state.personalReportResult)}</p>`:''}</section>`+
    (isChief()?`<section class="card" style="margin-top:13px"><h2>Тестовый отчёт в чат</h2><p class="muted">Обе винодельни, без оплаты. Сообщение будет помечено как тестовое.</p><form id="test-team-report"><label class="field">Дата<input name="day" type="date" required max="${today()}" value="${esc(state.reportDate||today())}"></label><button class="btn primary">Отправить тестовый отчёт</button></form>${state.testReportResult?`<p role="status">${esc(state.testReportResult)}</p>`:''}</section>`:'')+
    `<section class="card" style="margin-top:13px"><h2>Telegram и MAX — один профиль</h2><p class="muted">Откройте бота во втором мессенджере и выберите «Связать по номеру телефона». Затем подтвердите запрос здесь. Код не нужен.</p>
    ${action('Обновить запросы','phone-refresh','quiet')}
    <div class="list">${state.phoneLinks.map(item=>`<div class="list-row"><div><strong>${esc(item.platform==='telegram'?'Telegram':'MAX')}</strong><small>Аккаунт ${esc(item.remote_id)}</small></div><div class="actions">${action('Это мой аккаунт','phone-approve','primary',`data-id="${item.id}"`)}${action('Отклонить','phone-reject','danger',`data-id="${item.id}"`)}</div></div>`).join('')||'<p class="muted">Нет запросов на привязку.</p>'}</div></section>`+
    (state.me.demo&&state.me.local_dw?`<section class="card" style="margin-top:13px"><div class="section-head"><h2>Сообщения бота</h2>${action('Обновить','personal-inbox','quiet')}</div>
    ${state.personalInbox===null?'<p class="muted">Здесь появятся уведомления этого профиля.</p>':
      `<div class="list">${state.personalInbox.map(item=>`<div class="list-row"><pre>${esc(item.body)}</pre></div>`).join('')||'<p class="muted">Пока сообщений нет.</p>'}</div>`}</section>`:'');
}
function entry() {
  const me=state.me;
  if(!me)return `<main class="entry"><h1>Полевые смены</h1><p class="muted">Откройте миниапп из бота в Telegram или MAX.</p></main>`;
  const title=me.bootstrap||state.invite?'Регистрация по приглашению':'Регистрация рабочего';
  return `<main class="entry"><section class="card"><h1>${title}</h1><p class="muted">Укажите ФИО и телефон. Логин и пароль для Винолога вам выдадут на поле.</p>
  <form id="register"><label class="field">Фамилия, имя, отчество<input name="full_name" autocomplete="name" required maxlength="120"></label>
  <label class="field">Телефон<input name="phone" type="tel" autocomplete="tel" placeholder="+7 900 000-00-00" required maxlength="35"></label>
  ${state.invite?`<input type="hidden" name="code" value="${esc(state.invite)}">`:''}
  <button class="btn primary">Зарегистрироваться</button></form>
  <details class="entry-attach" ${state.links?.kind==='attach'?'open':''}><summary>Уже работаю в бригаде</summary>
    <form id="attach"><label class="field">Номер телефона существующего профиля<input name="phone" type="tel" autocomplete="tel" required maxlength="35" placeholder="+7 900 000-00-00"></label><button class="btn">Связать по номеру телефона</button></form>
    ${state.phoneLinkPending?`<p class="notice">Запрос создан на 10 минут. Откройте «Профиль» в уже привязанном мессенджере, обновите запросы и подтвердите свой аккаунт.</p>${action('Проверить привязку','phone-check','quiet')}`:''}
  </details>
  </section></main>`;
}
function render() {
  const tgBack=window.Telegram?.WebApp?.BackButton;
  if(state.page!=='calendar'||state.dwLinks)tgBack?.show();else tgBack?.hide();
  if(!state.me?.profile){root.innerHTML=entry();return;}
  root.innerHTML=shell(({calendar:calendarView,mine:mineView,team:teamView,profile:profileView})[state.page]());
}
async function handle(name,data) {
  if(name==='request-confirmations'){
    state.confirmDay=document.querySelector('#confirmation-day input[name="day"]').value;
    if(!await ask('Запросить подтверждения?', 'Участники, записанные на '+state.confirmDay+', получат запрос в личном чате с ботом.','Запустить'))return;
    const result=await api('/team-confirmations/'+state.confirmDay+'/request','POST');await loadPage();toast('Новых запросов: '+result.requested);return;
  }
  if(name==='confirm-shift'){
    if(data.answer==='declined'&&!await ask('Отказаться от смены?','Запись будет отменена, место освободится.','Не выйду'))return;
    await api('/my-confirmations/'+data.day,'POST',{answer:data.answer});await loadPage();toast('Ответ сохранён');return;
  }
  if(name==='app-back'){
    if(state.page==='team'&&state.dwLinks){
      if(state.dwTenant){state.dwTenant=null;state.dwCandidates=[];}else state.dwLinks=null;
      render();window.scrollTo(0,0);return;
    }
    state.page='calendar';render();await loadPage();window.scrollTo(0,0);return;
  }
  if(name==='retry-start'){
    root.innerHTML='<div class="loading" role="status">Повторяем подключение…</div>';
    try {await start();}catch(error){showStartupError(error);}return;
  }

  const day=selected();
  if(name==='roster-show'){state.rosterRequested=true;await loadRoster();render();return;}
  if(name==='details-edit'){state.editShift=true;render();return;}
  if(name==='details-cancel'){state.editShift=false;render();return;}
  if(name==='phone-refresh'){await loadPage();return;}
  if(name==='phone-check'){await loadMe();return;}
  if(name==='phone-approve'){
    if(await ask('Это ваш аккаунт?','Подтверждайте только свой аккаунт во втором мессенджере. Он получит доступ к вашему профилю и роли.','Подтвердить')){
      await api('/phone-links/'+data.id+'/approve','POST');await loadPage();toast('Мессенджер привязан');
    }return;
  }
  if(name==='phone-reject'){await api('/phone-links/'+data.id,'DELETE');await loadPage();return;}
  if(name==='navigate'){
    state.page=data.page;state.links=null;state.editForeman=null;render();window.scrollTo(0,0);
    // Render current session data immediately; refresh without blocking navigation.
    loadPage().catch(error=>toast(error.message,true));return;
  }
  if(name==='week'){state.week=Number(data.index);const week=state.dates.slice(state.week*7,state.week*7+7);state.selected=week.find(x=>x.date>=today())?.date||week[0].date;await loadRoster();}
  if(name==='select-day'||name==='mine-day'){
    state.selected=data.date;state.editForeman=null;state.editShift=false;state.rosterRequested=false;state.week=state.dates.findIndex(x=>x.date===data.date)>=7?1:0;state.page='calendar';await loadRoster();
  }
  if(name==='foreman-edit'){state.editForeman=day.date;render();document.querySelector('#shift-foreman').focus();return;}
  if(name==='foreman-cancel')state.editForeman=null;
  if(name==='book'){const r=await api('/shifts/'+day.date+'/booking','POST');toast(r.state==='queued'?'Вы в очереди':'Место за вами');await loadPage();return;}
  if(name==='cancel' && await ask('Отменить запись?',`Дата смены · ${full(day.date)}.`,'Отменить запись')){
    await api('/shifts/'+day.date+'/booking','DELETE');state.move=null;toast('Запись отменена');await loadPage();return;
  }
  if(name==='move-start'){state.move=day.date;toast('Выберите другую рабочую дату');}
  if(name==='stop-move')state.move=null;
  if(name==='move-commit' && await ask('Перенести запись?',`С ${short(state.move)} на ${short(day.date)}.`,'Перенести')){
    await api('/bookings/move','POST',{source:state.move,destination:day.date});state.move=null;toast('Запись перенесена');await loadPage();return;
  }
  if(name==='open'||name==='close'){
    if(name==='open'||await ask('Закрыть смену?',`Записи на ${short(day.date)} освободятся. Бот уведомит участников.`,'Закрыть смену')){
      await api('/shifts/'+day.date,'PUT',{state:name==='open'?'open':'closed'});await loadPage();return;
    }
  }
  if(name==='booking-reopen'){
    if(await ask('Открыть запись на завтра?','Сотрудники снова смогут записываться на '+short(day.date)+'. Существующий состав сохранится.','Открыть запись')){
      await api('/shifts/'+day.date+'/booking/reopen','POST');await loadPage();toast('Запись открыта вручную');
    }
    return;
  }
  if(name==='weather'){await api('/weather/refresh','POST');toast('Прогноз обновлён');await loadPage();return;}
  if(name==='personal-inbox')state.personalInbox=await api('/demo/messages');
  if(name==='team-refresh'){await loadPage();return;}
  if(name==='dw-open'){state.dwLinks=await api('/dw/profile-links/'+data.id);state.dwTenant=null;state.dwCandidates=[];render();return;}
  if(name==='dw-close'){state.dwLinks=null;state.dwCandidates=[];render();return;}
  if(name==='dw-pick'){state.dwTenant=data.tenant;state.dwCandidates=[];render();return;}
  if(name==='dw-wineries'){state.dwTenant=null;state.dwCandidates=[];render();return;}
  if(name==='dw-save'){
    const winery=state.dwLinks.wineries.find(w=>w.tenant_id===state.dwTenant);
    const person=state.dwCandidates.find(p=>p.tenant_id===state.dwTenant&&p.dw_person_id===data.person);
    if(!person)return;
    if(!await ask('Сохранить привязку?',state.dwLinks.profile.full_name+' → '+winery.tenant_name+' → '+person.full_name+' (ID '+person.dw_person_id+').'+(winery.dw_person_id?' Текущая привязка будет заменена.':''),'Сохранить'))return;
    await api('/dw/profile-links/'+state.dwLinks.profile.id,'PUT',{tenant_id:state.dwTenant,dw_person_id:person.dw_person_id,day:state.dwDay});
    state.dwLinks=await api('/dw/profile-links/'+state.dwLinks.profile.id);state.dwTenant=null;state.dwCandidates=[];render();toast('Привязка сохранена');return;
  }
  if(name==='team-role'){
    const person=state.team.find(p=>p.id===Number(data.id));
    if(!person)return;
    if(await ask('Изменить роль?',person.full_name+' → '+roles[data.role]+'.'+(data.role==='chief'?' Участник сможет управлять командой и повышать других.':''),'Назначить')){
      await api('/team/'+person.id+'/role','PUT',{role:data.role});
      state.foremen=[];
      await loadPage();toast('Роль обновлена');
    }
    return;
  }
  if(name==='invite')state.links={...await api('/invites/'+document.querySelector('#invite-role').value,'POST'),kind:'invite'};
  if(name==='subscribe')state.links={...await api('/subscriptions/invite','POST'),kind:'subscription'};
  if(name==='copy-link'){await navigator.clipboard.writeText(state.links.telegram||state.links.max||state.links.code);toast('Скопировано');}
  if(name==='demo-client'){await api('/demo/subscription','POST',{code:state.links.code});state.links=null;await loadPage();return;}
  if(name==='revoke'&&await ask('Отозвать подписку?','Заказчик перестанет получать новые отчёты.','Отозвать')){
    await api('/subscriptions/'+data.platform+'/'+data.remote,'DELETE');await loadPage();return;
  }
  render();
}
async function perform(node,work) {
  if(state.busy)return;
  state.busy=true;
  if(node)node.disabled=true;
  try {await work();}
  catch(error){toast(error.message,true);}
  finally {if(node)node.disabled=false;state.busy=false;}
}
root.addEventListener('click',event=>{
  const button=event.target.closest('button[data-action]');
  if(button)perform(button,()=>handle(button.dataset.action,button.dataset));
});
root.addEventListener('change',event=>{
  const input=event.target;
  if(input.closest('#dw-load')){state.dwDay=input.value;state.dwCandidates=[];render();return;}
  if(input.id==='demo-role')perform(input,()=>demo(input.value));
  if(input.id==='shift-foreman')perform(input,async()=>{
    const day=selected();
    const {assigned}=await api('/shifts/'+day.date+'/foreman','PUT',{profile_id:input.value?Number(input.value):null});
    day.foreman_id=assigned;
    day.foreman=state.foremen.find(p=>p.id===assigned)?.full_name||null;
    state.editForeman=null;
    render();
    toast(assigned===state.me.profile.id?'Вы назначены ответственным бригадиром':assigned?'Бригадир назначен':'Назначение снято');
  });
});
root.addEventListener('input',event=>{
  if(event.target.id==='dw-search'){
    const query=event.target.value.toLowerCase().trim();
    root.querySelectorAll('[data-dw-search]').forEach(row=>{row.style.display=row.dataset.dwSearch.includes(query)?'':'none';});
  }
  if(event.target.id==='team-search'){
    const query=event.target.value.toLowerCase().trim();
    root.querySelectorAll('[data-team-search]').forEach(row=>{row.style.display=row.dataset.teamSearch.includes(query)?'':'none';});
  }
});
root.addEventListener('submit',event=>{
  event.preventDefault();
  const data=Object.fromEntries(new FormData(event.target));
  perform(event.submitter,async()=>{
    if(event.target.id==='confirmation-day'){state.confirmDay=data.day;await loadPage();return;}
    if(event.target.id==='dw-load'){
      state.dwDay=data.day;state.dwCandidates=(await api('/dw/people?day='+encodeURIComponent(data.day))).people;render();return;
    }
    if(event.target.id==='my-production-report'){
      state.personalReportDay=data.day;state.personalReportResult='Получаем вашу выработку из DW и отправляем в личный чат…';render();
      const result=await api('/my-production-report','POST',{day:data.day});
      const labels={pending:'Бот пока не доставил отчёт. Попробуйте позже; повтор не создаст копию.',sent:'Отчёт доставлен в ваш личный чат с ботом.',sending:'Бот отправляет отчёт. Проверьте личный чат через несколько секунд.',uncertain:'Бот не подтвердил доставку. Проверьте личный чат; повторная отправка отключена во избежание дубля.',rejected:'Сообщение не доставлено. Откройте личный чат с ботом, нажмите /start и проверьте, что бот не заблокирован.'};
      state.personalReportResult=labels[result.status]||result.status;render();return;
    }
    if(event.target.id==='test-team-report'){
      state.reportDate=data.day;
      if(!await ask('Отправить тестовый отчёт?','Дата: '+data.day+'. Данные обеих виноделен будут отправлены в настроенный чат без денег.','Отправить'))return;
      const result=await api('/test-team-report','POST',{day:data.day});
      const labels={sent:'Отчёт отправлен в чат.',sending:'Отправка уже выполняется.',uncertain:'Результат отправки неизвестен. Проверьте чат; автоматический повтор отключён.',rejected:'Telegram отклонил сообщение. Проверьте права бота.'};
      state.testReportResult=(result.duplicate?'Повторная отправка не выполнена. ':'')+(labels[result.status]||result.status);render();return;
    }
    if(event.target.id==='shift-details'){
      await api('/shifts/'+selected().date+'/details','PUT',data);state.editShift=false;await loadPage();toast('Информация о смене сохранена');return;
    }
    if(event.target.id==='attach'){
      const result=await api('/phone-links','POST',data);state.phoneLinkPending=!!result.pending;await loadMe();return;
    }
    await api('/register','POST',data);
    toast('Регистрация завершена. Логин и пароль вам выдадут на поле.');
    await loadMe();
  });
});
async function start() {
  let platform, init;
  const tg=window.Telegram?.WebApp;
  const max=window.WebApp;
  const hash=new URLSearchParams(location.hash.slice(1));
  if(tg?.initData||hash.get('tgWebAppData')){platform='telegram';init=tg?.initData||hash.get('tgWebAppData');}
  else if(max?.initData||hash.get('WebAppData')){platform='max';init=max?.initData||hash.get('WebAppData');}
  const ready=()=>{window.Telegram?.WebApp?.ready();window.Telegram?.WebApp?.expand();window.WebApp?.ready?.();const back=window.Telegram?.WebApp?.BackButton;if(back){back.offClick(goBack);back.onClick(goBack);if(state.page!=='calendar'||state.dwLinks)back.show();else back.hide();}};
  ready();window.addEventListener('messenger-sdk-ready',ready,{once:true});
  if(platform){
    const session=await api('/bootstrap','POST',{platform,init_data:init});
    const payload=session.start||new URLSearchParams(location.search).get('start')||'';
    if(payload.startsWith('inv_'))state.invite=payload.slice(4);
    if(payload.startsWith('link_'))state.links={kind:'attach',code:payload.slice(5)};
    state.token=session.token;state.me=session.me;state.foremen=session.foremen;
    if(session.calendar){state.dates=session.calendar.dates;state.capacity=session.calendar.capacity;state.selected=today();}
    render();
    if(state.me.profile)api('/my-confirmations').then(items=>{state.confirmations=items;render();}).catch(()=>{});
  } else if((await api('/health')).demo) {
    const invitation=new URLSearchParams(location.search).get('demo_invite');
    if(invitation){
      state.invite=invitation;
      state.token=(await api('/demo/guest','POST',{code:invitation})).token;
      history.replaceState(null,'',location.pathname);
      await loadMe();
    } else await demo('chief');
  } else render();
}
function showStartupError(error){
  root.innerHTML=`<main class="entry"><h1>Полевые смены</h1><p class="muted">${esc(error.message)}</p>${action('Повторить загрузку','retry-start','primary')}</main>`;
}
function goBack(){perform(null,()=>handle('app-back',{}));}
window.addEventListener('error',event=>{if(!state.me)showStartupError(new Error('Не удалось запустить приложение. Обновите Telegram и повторите загрузку.'));});
start().catch(showStartupError);
