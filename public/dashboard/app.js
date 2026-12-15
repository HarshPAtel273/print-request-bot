(() => {
  'use strict';
  const app = document.getElementById('app');
  const state = {tickets:[],today:'',statuses:{},view:'all',search:'',status:'',paper:'',printer:'',due:'',sort:'due',signedIn:false,loading:false};
  const finished = t => ['collected','closed'].includes(t.status);
  const active = t => !finished(t) && t.status !== 'returned';
  const node = (tag, attrs={}, ...children) => {
    const el = document.createElement(tag);
    for (const [key,value] of Object.entries(attrs)) {
      if (key.startsWith('on')) el.addEventListener(key.slice(2).toLowerCase(),value);
      else if (key === 'class') el.className=value;
      else if (key === 'text') el.textContent=value;
      else if (key === 'value') el.value=value ?? '';
      else if (key === 'checked') el.checked=!!value;
      else if (key === 'disabled') el.disabled=!!value;
      else el.setAttribute(key,value);
    }
    children.flat().forEach(c=>{if(c != null) el.append(c?.nodeType ? c : document.createTextNode(String(c)));});
    return el;
  };
  const txt = (tag,text,cls) => node(tag,{text,...(cls?{class:cls}:{})});
  const button = (text,onClick,cls='') => node('button',{type:'button',text,onClick,class:cls});
  const badge = (text,cls='') => txt('span',text,`badge ${cls}`);
  const size = bytes => bytes == null ? 'Original file' : bytes >= 1024**3 ? `${(bytes/1024**3).toFixed(2)} GB` : `${(bytes/1024**2).toFixed(1)} MB`;
  const dateLabel = value => value ? new Date(`${value}T12:00:00`).toLocaleDateString(undefined,{month:'short',day:'numeric',year:'numeric'}) : 'Not planned';
  const timestamp = value => value ? new Date(value).toLocaleString() : '—';
  const dayAfter = (iso,days) => {const d=new Date(`${iso}T12:00:00Z`);d.setUTCDate(d.getUTCDate()+days);return d.toISOString().slice(0,10);};
  const statusLabel = status => state.statuses[status] || status;
  let toastTimer, refreshTimer, fileUrl;
  function toast(message) { const el=document.getElementById('toast');el.textContent=message;el.className='visible';clearTimeout(toastTimer);toastTimer=setTimeout(()=>el.className='',5000); }
  async function api(body,query='') {
    const response=await fetch(`/api/dashboard${query}`,{method:body?'POST':'GET',credentials:'same-origin',cache:'no-store',
      ...(body ? {headers:{'Content-Type':'application/json'},body:JSON.stringify(body)} : {})});
    let data;
    try{data=await response.json();}catch{throw Error('The dashboard could not connect. Please try again.');}
    if (!response.ok) {
      if(response.status===401 && body?.kind!=='login') signOutLocal();
      throw Error(data.error || 'Please try again.');
    }
    return data;
  }
  function brand() {return node('div',{class:'brand'},txt('span','P','brand-icon'),node('div',{},txt('strong','Print Desk'),txt('small','PRINT OPERATIONS')));}
  function signOutLocal() {
    state.signedIn=false;state.tickets=[];clearInterval(refreshTimer);refreshTimer=null;
    document.querySelectorAll('dialog').forEach(d=>d.remove());
    if(fileUrl){URL.revokeObjectURL(fileUrl);fileUrl=null;}
    renderLogin();
  }
  function renderLogin(error='') {
    const form=node('form',{class:'login-form'},txt('span','YOUR WORKSPACE','eyebrow'),txt('h2','Welcome to your print desk.'),
      txt('p','Every request, original file, and deadline. All in one place.','muted'),
      node('label',{},'Dashboard password',node('input',{name:'password',type:'password',autocomplete:'current-password',required:'',maxlength:'200'})),
      button('Sign in',()=>form.requestSubmit(),'primary'),txt('p','A private workspace for your printing team.','login-foot'));
    if(error)form.prepend(txt('div',error,'error-banner'));
    form.addEventListener('submit',async e=>{
      e.preventDefault();form.querySelector('.error-banner')?.remove();const btn=form.querySelector('button');btn.disabled=true;
      try{await api({kind:'login',password:form.elements.password.value});await loadTickets();}
      catch(err){form.prepend(txt('div',err.message,'error-banner'));}
      finally{btn.disabled=false;}
    });
    app.replaceChildren(node('main',{class:'login'},node('section',{class:'login-story'},brand(),txt('h1','A clear view of what’s next.'),
      txt('p','Plan the queue. Check the artwork. Get every print where it needs to go.'),
      node('div',{class:'login-art','aria-hidden':'true'},txt('span','01\nReview'),txt('span','02\nPlan'),txt('span','03\nPrint'))),form));
  }
  async function loadTickets(initial=false) {
    if(state.loading)return;
    state.loading=true;
    const old=state.tickets;
    try{
      let after=0,rows=[],data;
      do {
        data=await api(null,after?`?after=${after}`:'');rows.push(...data.tickets);after=data.next;
      } while(after != null);
      state.tickets=rows;state.today=data.today;state.statuses=data.statuses;state.signedIn=true;
      renderDashboard();
      if(!refreshTimer)refreshTimer=setInterval(()=>{if(state.signedIn && !document.hidden && !document.querySelector('dialog[open]'))loadTickets().catch(err=>toast(err.message));},60000);
    }catch(error){
      state.tickets=state.signedIn ? old : [];
      if(initial && !state.signedIn){renderLogin(error.message.includes('Sign in')?'':error.message);return;}
      throw error;
    }finally{state.loading=false;}
  }
  function filteredTickets() {
    const q=state.search.toLowerCase();
    let rows=state.tickets.filter(t=>{
      if(state.view==='pending' && t.status!=='pending')return false;
      if(state.view==='hold' && (t.plan_status!=='hold' || finished(t)))return false;
      if(state.view==='completed' && !finished(t))return false;
      if(state.view==='active' && !active(t))return false;
      if(state.status && t.status!==state.status)return false;
      if(state.paper && t.paper!==state.paper)return false;
      if(state.printer && t.printer_type!==state.printer)return false;
      if(q && ![t.id,t.requester_id,t.requester_name,t.username,t.paper,t.printer_type,t.size,t.destination,t.purpose,t.staff_notes,...t.files.map(f=>f.file_name)].join(' ').toLowerCase().includes(q))return false;
      if(state.due==='overdue' && (!active(t)||t.due_date>=state.today))return false;
      if(state.due==='today' && (!active(t)||t.due_date!==state.today))return false;
      if(state.due==='week' && (!active(t)||t.due_date<state.today||t.due_date>dayAfter(state.today,7)))return false;
      if(state.due==='unplanned' && (!active(t)||t.scheduled_date))return false;
      return true;
    });
    rows.sort((a,b)=>{
      if(state.sort==='newest')return b.id-a.id;
      if(state.sort==='oldest')return a.id-b.id;
      if(state.sort==='priority'){const p={urgent:0,high:1,normal:2};return (p[a.priority]-p[b.priority])||a.due_date.localeCompare(b.due_date)||b.id-a.id;}
      if(state.sort==='planned')return (a.scheduled_date||'9999').localeCompare(b.scheduled_date||'9999')||a.due_date.localeCompare(b.due_date);
      const rank=t=>finished(t)?2:t.status==='returned'?1:0;
      return rank(a)-rank(b)||a.due_date.localeCompare(b.due_date)||b.id-a.id;
    });
    return rows;
  }
  function chooseView(view) {state.view=view;state.due='';renderDashboard();}
  function renderDashboard() {
    if(!state.signedIn)return;
    const count = fn=>state.tickets.filter(fn).length;
    const nav=node('nav',{class:'nav','aria-label':'Dashboard views'});
    for(const [key,label,n] of [['all','All tickets',state.tickets.length],['active','Open requests',count(active)],['pending','To approve',count(t=>t.status==='pending')],['planner','Print planner',null],['hold','On hold',count(t=>t.plan_status==='hold'&&!finished(t))],['completed','Completed',count(finished)]])
      nav.append(button(label,()=>chooseView(key),state.view===key?'active':''));
    [...nav.children].forEach((el,i)=>{const counts=[state.tickets.length,count(active),count(t=>t.status==='pending'),null,count(t=>t.plan_status==='hold'&&!finished(t)),count(finished)];if(counts[i]!=null)el.append(txt('span',counts[i],'count'));});
    const sidebar=node('aside',{class:'sidebar'},brand(),nav,node('div',{class:'sidebar-bottom'},
      button('Change password',changePassword,'quiet'),button('Sign out',async()=>{try{await api({kind:'logout'});signOutLocal();}catch(e){toast(e.message);}},'quiet'),
      txt('p','Connected to your live print requests. Changes save to the same printer desk.','sidebar-note')));
    const title={all:'All print requests',active:'Open requests',pending:'Requests to approve',planner:'Plan your next prints',hold:'Requests on hold',completed:'Completed requests'}[state.view];
    const main=node('main',{class:'main'},node('header',{class:'topline'},node('div',{},txt('span','YOUR PRINT WORKSPACE','eyebrow'),txt('h1',title),txt('p','Every file, deadline, and print detail at a glance.','muted small')),
      node('div',{class:'right'},txt('span',`Updated ${new Date().toLocaleTimeString([],{hour:'2-digit',minute:'2-digit'})}`,'live'),
        button('Refresh',async()=>{try{await loadTickets();toast('Your queue is up to date.');}catch(e){toast(e.message);}},'quiet'),button('Export CSV',exportCSV))));
    const stats=node('section',{class:'stats','aria-label':'Queue overview'});
    const cards=[['Open requests',count(active),'Waiting to be completed','',()=>chooseView('active')],
      ['Past due',count(t=>active(t)&&t.due_date<state.today),'Need your attention','warn',()=>{state.view='all';state.due='overdue';renderDashboard();}],
      ['Due in 7 days',count(t=>active(t)&&t.due_date>=state.today&&t.due_date<=dayAfter(state.today,7)),'Coming up next','',()=>{state.view='all';state.due='week';renderDashboard();}],
      ['On hold',count(t=>t.plan_status==='hold'&&!finished(t)),'Set aside for later','',()=>chooseView('hold')]];
    for(const [label,n,sub,cls,action] of cards){const b=button('',action,`stat ${cls}`);b.append(txt('div',label,'label'),txt('strong',n),txt('span',sub));stats.append(b);}
    main.append(stats,node('section',{class:'workspace',id:'workspace'}),txt('p','CSV exports follow the current filters. Status changes notify the requester; planning notes, priority, and hold settings stay in your desk.','export-hint'));
    app.replaceChildren(node('div',{class:'layout'},sidebar,main));renderWorkspace();
  }
  function selectControl(label,value,options,onChange) {
    const select=node('select',{'aria-label':label,onChange:e=>onChange(e.target.value)});
    options.forEach(([key,text])=>select.append(node('option',{value:key,text})));
    select.value=value;return select;
  }
  function renderWorkspace() {
    const workspace=document.getElementById('workspace');if(!workspace)return;
    const toolbar=node('div',{class:'toolbar'},node('input',{type:'search',class:'search',placeholder:'Search ticket, requester, file, destination…','aria-label':'Search tickets',value:state.search,onInput:e=>{state.search=e.target.value;renderResults();}}),
      selectControl('Status',state.status,[['','All statuses'],...Object.entries(state.statuses)],value=>{state.status=value;renderResults();}),
      selectControl('Paper material',state.paper,[['','All materials'],...Array.from(new Set(state.tickets.map(t=>t.paper))).sort().map(v=>[v,v])],value=>{state.paper=value;renderResults();}),
      selectControl('Due date filter',state.due,[['','Any due date'],['overdue','Past due'],['today','Due today'],['week','Due in 7 days'],['unplanned','Not planned yet']],value=>{state.due=value;renderResults();}),
      selectControl('Sort tickets',state.sort,[['due','Soonest due first'],['planned','Planned print date'],['priority','Highest priority'],['newest','Newest first'],['oldest','Oldest first']],value=>{state.sort=value;renderResults();}));
    const printers=[...new Set(state.tickets.map(t=>t.printer_type).filter(Boolean))].sort();
    if(printers.length)toolbar.append(selectControl('Printer',state.printer,[['','All printers'],...printers.map(v=>[v,v])],value=>{state.printer=value;renderResults();}));
    toolbar.append(button('Clear filters',()=>{Object.assign(state,{search:'',status:'',paper:'',printer:'',due:'',sort:'due'});renderWorkspace();},'quiet'));
    workspace.replaceChildren(toolbar,node('div',{id:'results'}));renderResults();
  }
  function renderResults() {
    const area=document.getElementById('results');if(!area)return;
    const tickets=filteredTickets();
    const fileCount=tickets.reduce((n,t)=>n+t.files.length,0);
    const resultLine=node('div',{class:'result-line'},txt('span',`${tickets.length} of ${state.tickets.length} tickets · ${fileCount} ${fileCount===1?'file':'files'}`),
      txt('span',state.view==='planner'?'Plan dates are separate from requested due dates.':'All submitted tickets, including returned and completed requests.'));
    if(!tickets.length){area.replaceChildren(resultLine,node('div',{class:'empty'},txt('strong','No tickets in this view.'),txt('span','Try clearing your filters or selecting All tickets.')));return;}
    if(state.view==='planner'){area.replaceChildren(resultLine,renderBoard(tickets));return;}
    const table=node('table',{},node('thead',{},node('tr',{},...['Ticket / requester','Print files','Size / copies','Paper / printer','Due / plan','Status / priority','Destination / purpose',''].map(h=>txt('th',h)))));
    const body=node('tbody');
    tickets.forEach(t=>{
      const due=node('td',{class:`due ${active(t)&&t.due_date<state.today?'overdue':''}`},txt('strong',dateLabel(t.due_date)),txt('span',active(t)&&t.due_date<state.today?'Past due':'Requested due','sub'),
        txt('span',t.plan_status==='hold'?'On hold':t.scheduled_date?`Print ${dateLabel(t.scheduled_date)}`:'Print date not set','sub'));
      const tags=node('div',{class:'row-tags'});if(t.priority!=='normal')tags.append(badge(t.priority,t.priority));if(t.plan_status==='hold')tags.append(badge('On hold','hold'));
      body.append(node('tr',{},node('td',{},button(`#${t.id}`,()=>openTicket(t.id),'ticket-id-button'),txt('span',t.requester_name||`Requester ${t.requester_id}`,'sub'),t.username?txt('span',`@${t.username}`,'sub'):null,
        t.source?txt('span',t.source,'sub'):null),
        node('td',{},node('div',{class:'file-links'},...t.files.map(f=>{const b=button('',()=>openFile(t,f));b.className='file-link';b.append(document.createTextNode(f.file_name),txt('small',size(f.file_size)));return b;}))),
        node('td',{},txt('strong',t.size),txt('span',`${t.copies} ${t.copies===1?'copy':'copies'} per file`,'sub'),txt('span',`${t.copies*t.files.length} total prints`,'sub')),
        node('td',{},txt('strong',t.paper),txt('span',t.printer_type||'Printer not assigned','sub')),due,
        node('td',{},badge(statusLabel(t.status),t.status),tags),
        node('td',{class:'ticket-purpose'},txt('strong',t.destination),txt('span',t.purpose,'sub')),
        node('td',{},button('Open / edit',()=>openTicket(t.id),'quiet'))));
    });table.append(body);area.replaceChildren(resultLine,node('div',{class:'table-scroll'},table));
  }
  function renderBoard(tickets) {
    const needsPrint=t=>['pending','approved','printing','printed'].includes(t.status);
    const upcoming=t=>needsPrint(t)&&t.due_date>=state.today;
    const columns=[['Past due',t=>needsPrint(t)&&t.due_date<state.today],['Today',t=>upcoming(t)&&t.scheduled_date===state.today],
      ['Next 7 days',t=>upcoming(t)&&t.scheduled_date>state.today&&t.scheduled_date<=dayAfter(state.today,7)],
      ['Later / not planned',t=>upcoming(t)&&(!t.scheduled_date||t.scheduled_date>dayAfter(state.today,7)||t.scheduled_date<state.today)]];
    const board=node('div',{class:'board'});
    columns.forEach(([label,predicate])=>{
      const rows=tickets.filter(t=>predicate(t)&&t.plan_status!=='hold');
      const column=node('section',{class:'board-column'},node('h3',{},label,badge(rows.length)));
      for(const t of rows) {const b=button('',()=>openTicket(t.id),'board-ticket');b.append(txt('strong',`#${t.id} · ${t.requester_name||t.destination}`),
        txt('p',`${t.files.length} ${t.files.length===1?'file':'files'} · ${t.size} · ${t.copies} copies`),txt('p',t.paper),txt('small',`Due ${dateLabel(t.due_date)}`),
        ...(t.scheduled_date?[txt('p',`Planned ${dateLabel(t.scheduled_date)}`)]:[]),node('div',{class:'row-tags'},badge(statusLabel(t.status),t.status),t.priority!=='normal'?badge(t.priority,t.priority):null));column.append(b);}
      if(!rows.length)column.append(txt('p','Nothing here.','muted small'));board.append(column);
    });return board;
  }
  function makeDialog(title,meta='',cls='') {
    const dialog=node('dialog',{class:cls});
    const close=()=>{dialog.close();dialog.remove();};
    const header=node('div',{class:'dialog-top'},node('div',{},txt('h2',title),meta?txt('div',meta,'meta'):null),button('×',close));
    header.querySelector('button').setAttribute('aria-label','Close');dialog.append(header);
    dialog.addEventListener('close',()=>dialog.remove(),{once:true});document.body.append(dialog);return {dialog,close,header};
  }
  function field(label,key,value,type='text',options=null) {
    let control;
    if(options){control=node('select',{name:key,id:`edit-${key}`});options.forEach(([k,v])=>control.append(node('option',{value:k,text:v})));control.value=value||'';}
    else if(type==='textarea')control=node('textarea',{name:key,id:`edit-${key}`,maxlength:key==='staff_notes'?'4000':'500'},value||'');
    else control=node('input',{type,name:key,id:`edit-${key}`,value:value||'',...(type==='number'?{min:'1',max:'10000',step:'1'}:{})});
    return node('label',{},label,control);
  }
  async function openTicket(id) {
    try {
      const {ticket:t}=await api(null,`?ticket_id=${id}`);
      const {dialog,close}=makeDialog(`Ticket #${t.id}`,`${t.requester_name||`Requester ${t.requester_id}`} ${t.username?`· @${t.username}`:''} · Submitted ${timestamp(t.created_at)}`);
      const form=node('form');
      const files=node('section',{class:'form-section'},node('div',{class:'section-heading'},txt('h3',`Print files · ${t.files.length}`),txt('span','Original quality','helper')),
        txt('p','Open or download the originals. For files above 20 MB, add the original from your computer once to make a private browser copy.','helper'),node('div',{id:'ticket-files',class:'files-panel'}));
      const statuses=Object.entries(state.statuses).filter(([key])=>!['printing','printed'].includes(key)||key===t.status);
      const details=node('section',{class:'form-section'},txt('h3','Print details'),node('div',{class:'form-grid'},
        field('Print size (inches)','size',t.size),field('Paper / material','paper',t.paper),field('Copies per file','copies',t.copies,'number'),field('Requested due date','due_date',t.due_date,'date'),
        field('Where is it going?','destination',t.destination),field('What is it for?','purpose',t.purpose,'textarea')));
      const planning=node('section',{class:'form-section'},txt('h3','Your print plan'),node('div',{class:'form-grid'},
        field('Queue plan','plan_status',t.plan_status,'text',[['queued','In queue'],['scheduled','Scheduled'],['hold','On hold']]),
        field('Priority','priority',t.priority,'text',[['normal','Normal'],['high','High'],['urgent','Urgent']]),
        field('Planned print date','scheduled_date',t.scheduled_date,'date'),field('Printer / print type','printer_type',t.printer_type),
        node('div',{class:'wide'},field('Private notes / why it is on hold','staff_notes',t.staff_notes,'textarea'))),
        txt('p','Your plan, priority, assigned printer, and private notes are only visible in this dashboard.','helper'));
      const status=node('section',{class:'form-section'},txt('h3','Ticket status & collection'),node('div',{class:'form-grid'},
        field('Ticket status','status',t.status,'text',statuses),field('Estimated completion','estimated_completion',t.estimated_completion),
        field('Collection location / instructions','pickup_details',t.pickup_details,'textarea'),field('Reason for returning','return_reason',t.return_reason,'textarea')),
        txt('p','Changing the ticket status sends the requester an update. Approval needs an estimate, returning needs a reason, and ready for collection needs pickup details.','status-help'));
      const history=node('section',{class:'form-section'},txt('h3','Ticket history'),node('div',{class:'history'},...t.history.map(eventNode)));
      const content=node('div',{class:'dialog-body'},files,details,planning,status,history,
        txt('p',`Requester ID: ${t.requester_id} · Source: ${t.source||'Direct request'} · Updated ${timestamp(t.updated_at)}`,'helper'));
      const save=button('Save changes',()=>form.requestSubmit(),'primary');
      const footer=node('div',{class:'dialog-bottom'},txt('span','Saved changes sync with the bot.','helper'),node('div',{class:'buttons'},button('Cancel',close),save));
      form.append(content,footer);dialog.append(form);renderFileCards(t,dialog.querySelector('#ticket-files'));
      const original=()=>JSON.stringify(Object.fromEntries(new FormData(form)));let originalValues=original();
      const dirtyClose=event=>{if(original()!==originalValues && !window.confirm('Discard your unsaved changes?')){event?.preventDefault();return false;}close();return true;};
      dialog.addEventListener('cancel',e=>{e.preventDefault();dirtyClose();});
      dialog.querySelector('.dialog-top button').replaceWith(button('×',dirtyClose));dialog.querySelector('.dialog-top button').setAttribute('aria-label','Close ticket');
      footer.querySelector('.buttons button').replaceWith(button('Cancel',dirtyClose));
      form.addEventListener('submit',async e=>{
        e.preventDefault();content.querySelector('.error-banner')?.remove();save.disabled=true;save.textContent='Saving…';
        try{const result=await api({kind:'update',ticket_id:t.id,version:t.version,fields:Object.fromEntries(new FormData(form))});
          mergeTicket(result.ticket);originalValues=original();close();renderDashboard();toast(`Ticket #${t.id} saved.`);
        }catch(err){content.prepend(txt('div',err.message,'error-banner'));content.querySelector('.error-banner')?.scrollIntoView({block:'start'});}
        finally{save.disabled=false;save.textContent='Save changes';}
      });dialog.showModal();
    }catch(error){toast(error.message);}
  }
  function eventNode(event) {
    const labels={dashboard_edited:'Details or plan updated',browser_file_added:'Browser copy added',submitted:'Request submitted',resubmitted:'Request resubmitted'};
    let detail=event.detail||'';
    try{const data=JSON.parse(detail);if(data.changes){detail=Object.entries(data.changes).map(([key,value])=>`${key.replaceAll('_',' ')}: ${value}`).join('\n');if(data.plan)detail+=(detail?'\n':'')+`Plan: ${data.plan.plan_status} · ${data.plan.priority}${data.plan.scheduled_date?` · ${data.plan.scheduled_date}`:''}${data.plan.printer_type?` · ${data.plan.printer_type}`:''}${data.plan.staff_notes?`\nNotes: ${data.plan.staff_notes}`:''}`;}}catch{}
    return node('div',{class:'event'},txt('small',timestamp(event.created_at)),txt('strong',labels[event.event]||statusLabel(event.event)),detail?txt('p',detail):null);
  }
  function mergeTicket(ticket) {const index=state.tickets.findIndex(t=>t.id===ticket.id);if(index>=0)state.tickets[index]=ticket;}
  function renderFileCards(t,container) {
    container.replaceChildren(...t.files.map(f=>{
      const actions=node('div',{class:'file-actions'});
      if(f.browser_copy||f.can_import)actions.append(button('Preview',()=>openFile(t,f)),button('Download',()=>downloadFile(t,f)));
      const fileInput=node('input',{type:'file','aria-label':`Add browser copy of ${f.file_name}`,onChange:async e=>{
        const selected=e.target.files[0];if(!selected)return;
        const card=e.target.closest('.file-card'),status=card.querySelector('p');
        if(f.file_size!=null && selected.size!==f.file_size){toast('Choose the original file with the same size. Files are kept at their original quality.');e.target.value='';return;}
        card.querySelectorAll('button,input').forEach(el=>el.disabled=true);
        try{
          const {grant}=await api({kind:'file_grant',ticket_id:t.id,index:f.index,operation:'upload'});
          const {url}=await fileAPI({grant,action:'upload'});
          await uploadOriginal(url,selected,percent=>status.textContent=`Uploading original… ${percent}%`);
          const {receipt}=await fileAPI({grant,action:'complete'});
          const {ticket}=await api({kind:'attach_file',receipt});mergeTicket(ticket);Object.assign(t,ticket);renderFileCards(t,container);toast('Original browser copy added.');
        }catch(err){toast(err.message);status.textContent=err.message;card.querySelectorAll('button,input').forEach(el=>el.disabled=false);e.target.value='';}
      }});
      actions.append(node('label',{class:'upload-label'},f.browser_copy?'Update browser copy':'Add browser copy',fileInput));
      return node('div',{class:'file-card'},node('div',{},txt('strong',f.file_name),txt('p',`${size(f.file_size)} · ${f.browser_copy?'Private browser copy available':f.can_import?'Original available from Telegram':'Browser copy needed (over 20 MB)'}`)),actions);
    }));
  }
  async function fileAPI(body) {
    const response=await fetch('/api/files',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});
    let data;try{data=await response.json();}catch{throw Error('File storage could not respond. Please try again.');}
    if(!response.ok)throw Error(data.error||'Could not open this file.');return data;
  }
  function uploadOriginal(url,file,onProgress) {
    return new Promise((resolve,reject)=>{const xhr=new XMLHttpRequest();xhr.open('PUT',url);xhr.setRequestHeader('Content-Type','application/octet-stream');
      xhr.upload.onprogress=e=>{if(e.lengthComputable)onProgress(Math.round(e.loaded/e.total*100));};
      xhr.onload=()=>xhr.status>=200&&xhr.status<300?resolve():reject(Error('The upload did not finish. Please try again.'));
      xhr.onerror=()=>reject(Error('The upload connection was interrupted. Please try again.'));xhr.send(file);});
  }
  async function fileAccess(t,f) {
    const {grant}=await api({kind:'file_grant',ticket_id:t.id,index:f.index});
    const result=await fileAPI({grant,action:'download'});
    if(result.receipt){const {ticket}=await api({kind:'attach_file',receipt:result.receipt});mergeTicket(ticket);Object.assign(t,ticket);const container=document.getElementById('ticket-files');if(container)renderFileCards(t,container);}
    return result.url;
  }
  async function downloadFile(t,f) {
    toast('Preparing original download…');
    try{const url=await fileAccess(t,f);const link=node('a',{href:url,download:f.file_name,target:'_blank',rel:'noopener noreferrer'});document.body.append(link);link.click();link.remove();toast('Your original file is ready to download.');}
    catch(error){toast(error.message);}
  }
  async function openFile(t,f) {
    if(!f.browser_copy&&!f.can_import){await openTicket(t.id);toast('Add a browser copy next to this large file to open it here.');return;}
    const {dialog,header}=makeDialog(f.file_name,`${size(f.file_size)} · Original quality`,'preview-dialog');
    const body=node('div',{class:'dialog-body'},txt('p','Preparing your original file…','muted'));dialog.append(body);dialog.showModal();
    let localUrl,cleanupPdf;
    dialog.addEventListener('close',()=>{if(localUrl)URL.revokeObjectURL(localUrl);cleanupPdf?.();});
    try{
      const url=await fileAccess(t,f);
      if(!dialog.isConnected)return;
      const actions=node('div',{class:'preview-actions'},node('a',{href:url,download:f.file_name,target:'_blank',rel:'noopener noreferrer'},'Download original'));
      header.insertBefore(actions,header.lastChild);
      const extension=f.file_name.split('.').pop().toLowerCase();
      if(extension==='pdf'){
        cleanupPdf=await renderPDF(url,body);
        if(!dialog.isConnected)cleanupPdf();
        return;
      }
      const mime={pdf:'application/pdf',png:'image/png',jpg:'image/jpeg',jpeg:'image/jpeg',gif:'image/gif',webp:'image/webp',bmp:'image/bmp'}[extension];
      if(!mime){body.replaceChildren(txt('p','This file type can be downloaded and opened with your desktop software.','muted'));return;}
      const response=await fetch(url);if(!response.ok)throw Error('The preview could not load. Try downloading the original.');
      localUrl=URL.createObjectURL(new Blob([await response.blob()],{type:mime}));
      if(!dialog.isConnected){URL.revokeObjectURL(localUrl);return;}
      body.replaceChildren(extension==='pdf'?node('iframe',{src:localUrl,title:f.file_name}):node('img',{src:localUrl,alt:f.file_name}));
    }catch(error){body.replaceChildren(txt('p',error.message,'error-banner'));}
  }
  async function renderPDF(url,body) {
    const pdfjs=await import('/dashboard/vendor/pdf.mjs');
    pdfjs.GlobalWorkerOptions.workerSrc='/dashboard/vendor/pdf.worker.mjs';
    const task=pdfjs.getDocument({url,isEvalSupported:false,useWasm:false,disableAutoFetch:true,disableStream:true,
      cMapUrl:'/dashboard/vendor/cmaps/',cMapPacked:true,standardFontDataUrl:'/dashboard/vendor/standard_fonts/'});
    const doc=await task.promise;
    const first=await doc.getPage(1),viewport=first.getViewport({scale:1});
    body.classList.add('pdf-preview');
    body.replaceChildren(txt('p',`${doc.numPages} ${doc.numPages===1?'page':'pages'} · Scroll to read · Download original for printing`,'pdf-info'));
    let stopped=false;
    const tasks=new Map();
    const observer=new IntersectionObserver(entries=>{
      for(const entry of entries){
        const holder=entry.target;
        if(entry.isIntersecting && !tasks.has(holder)) {
          const job={cancelled:false,render:null};tasks.set(holder,job);
          (async()=>{
            const page=await doc.getPage(Number(holder.dataset.page));
            if(stopped||job.cancelled)return;
            const natural=page.getViewport({scale:1});
            const scale=Math.min(holder.clientWidth,900)/natural.width*Math.min(window.devicePixelRatio||1,1.5);
            const view=page.getViewport({scale});
            const canvas=node('canvas',{'aria-label':`Page ${holder.dataset.page}`});canvas.width=Math.round(view.width);canvas.height=Math.round(view.height);
            holder.replaceChildren(canvas);
            job.render=page.render({canvasContext:canvas.getContext('2d'),viewport:view});await job.render.promise;
          })().catch(error=>{if(!job.cancelled&&!stopped)holder.replaceChildren(txt('p',`Page ${holder.dataset.page} could not render. Download the original to view it.`,'helper'));});
        } else if(!entry.isIntersecting && tasks.has(holder)) {
          const job=tasks.get(holder);job.cancelled=true;job.render?.cancel();
          holder.querySelectorAll('canvas').forEach(canvas=>{canvas.width=1;canvas.height=1;});
          holder.replaceChildren(txt('span',`Page ${holder.dataset.page}`,'pdf-page-label'));tasks.delete(holder);
        }
      }
    },{root:body,rootMargin:'700px'});
    for(let i=1;i<=doc.numPages;i++) {
      const holder=node('div',{class:'pdf-page','data-page':i},txt('span',`Page ${i}`,'pdf-page-label'));
      holder.style.aspectRatio=`${viewport.width} / ${viewport.height}`;body.append(holder);observer.observe(holder);
    }
    return ()=>{stopped=true;observer.disconnect();for(const job of tasks.values()){job.cancelled=true;job.render?.cancel();}doc.destroy();};
  }
  function changePassword() {
    const {dialog,close}=makeDialog('Change dashboard password','This signs out other browser sessions.');
    const form=node('form',{class:'dialog-body password-form'},field('Current password','current_password','','password'),field('New password (at least 12 characters)','new_password','','password'),field('Confirm new password','confirm','','password'));
    form.elements.current_password.autocomplete='current-password';form.elements.new_password.autocomplete='new-password';form.elements.confirm.autocomplete='new-password';
    const save=button('Update password',()=>form.requestSubmit(),'primary');form.append(save);
    form.addEventListener('submit',async e=>{e.preventDefault();form.querySelector('.error-banner')?.remove();
      if(form.elements.new_password.value!==form.elements.confirm.value){form.prepend(txt('div','The new passwords do not match.','error-banner'));return;}
      save.disabled=true;try{await api({kind:'password',current_password:form.elements.current_password.value,new_password:form.elements.new_password.value});close();toast('Your dashboard password was updated.');}
      catch(err){form.prepend(txt('div',err.message,'error-banner'));}finally{save.disabled=false;}});
    dialog.append(form);dialog.showModal();
  }
  function exportCSV() {
    const keys=['id','requester_name','requester_id','username','source','status','plan_status','priority','due_date','scheduled_date','printer_type','size','paper','copies','destination','purpose','estimated_completion','pickup_details','return_reason','staff_notes','created_at','updated_at'];
    const safe=value=>{let s=String(value??'');if(/^[\s]*[=+@-]/.test(s))s="'"+s;return '"'+s.replaceAll('"','""')+'"';};
    const csv=[['Ticket',...keys.slice(1),'Files','Total prints'].map(safe).join(','),...filteredTickets().map(t=>[...keys.map(k=>t[k]),t.files.map(f=>f.file_name).join('; '),t.copies*t.files.length].map(safe).join(','))].join('\r\n');
    const url=URL.createObjectURL(new Blob(['\ufeff'+csv],{type:'text/csv;charset=utf-8'}));const link=node('a',{href:url,download:`print-desk-${state.today}.csv`});document.body.append(link);link.click();link.remove();setTimeout(()=>URL.revokeObjectURL(url),1000);
  }
  loadTickets(true);
})();
