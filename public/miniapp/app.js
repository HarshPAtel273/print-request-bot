(() => {
  const tg = window.Telegram?.WebApp;
  const root = document.getElementById('app');
  let current = null;
  let draftValues = {};
  let chosenTicket = null;
  let formStep = 0;
  let busy = false;
  let previewMode = false;
  let reportRange = 'month';
  const previewDraft = {data: {file_uploaded: true, files: [
    {file_name: 'sample-poster.pdf', file_size: 12582912},
    {file_name: 'sample-photo.png', file_size: 4194304}
  ]}};

  function el(tag, attrs = {}, ...children) {
    const node = document.createElement(tag);
    Object.entries(attrs).forEach(([key, val]) => {
      if (key === 'class') node.className = val;
      else if (key === 'text') node.textContent = val;
      else if (key === 'onClick') node.addEventListener('click', val);
      else if (key === 'value') node.value = val ?? '';
      else node.setAttribute(key, val);
    });
    children.flat().forEach(child => node.append(child?.nodeType ? child : document.createTextNode(child ?? '')));
    return node;
  }
  const text = (tag, value, cls) => el(tag, cls ? {class: cls, text: value} : {text: value});
  const btn = (label, onClick, variant = '') => el('button', {class: `btn ${variant}`, type: 'button', text: label, onClick});
  const card = (...items) => el('section', {class: 'card'}, ...items);
  const sectionTitle = (title, side) => el('div', {class: 'section-title'}, text('h2', title), side ? text('span', side) : '');
  function show(...nodes) { root.replaceChildren(...nodes); }
  function note(message, type = 'error') { return text('div', message, type === 'error' ? 'inline-error' : 'inline-success'); }
  function dateToday() { if (current?.today) return current.today; const d = new Date(); return `${d.getFullYear()}-${String(d.getMonth()+1).padStart(2,'0')}-${String(d.getDate()).padStart(2,'0')}`; }
  function fileSize(bytes) { return Number.isFinite(Number(bytes)) ? `${(Number(bytes)/1048576).toFixed(1)} MB` : 'Original document'; }
  function statusLabel(status) { return current?.statuses?.[status] || status; }
  function pill(status) { return text('span', statusLabel(status), `badge ${status}`); }
  function heading(label, title, subtitle) { return el('section', {class:'hero'}, text('span',label,'eyebrow'), text('h1',title), text('p',subtitle)); }
  function openBot() { tg?.close(); }
  function svgEl(tag, attrs = {}, ...children) {
    const node = document.createElementNS('http://www.w3.org/2000/svg', tag);
    Object.entries(attrs).forEach(([key, val]) => node.setAttribute(key, val));
    children.flat().forEach(child => { if (child != null) node.append(child.nodeType ? child : document.createTextNode(child)); });
    return node;
  }
  const fmt = value => Number(value || 0).toLocaleString();

  async function api(body, query = '') {
    if (!tg?.initData) throw new Error('Open this app from the Print Desk bot in Telegram.');
    const res = await fetch(`/api/app${query}`, {
      method: body ? 'POST' : 'GET',
      headers: {'X-Telegram-Init-Data': tg.initData, ...(body ? {'Content-Type':'application/json'} : {})},
      ...(body ? {body: JSON.stringify(body)} : {}), cache:'no-store'
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || 'Please try again.');
    return data;
  }
  async function refresh() {
    current = await api();
    if (current.role === 'printer') renderDesk();
    else if (current.role === 'reporter') renderReport();
    else renderRequester();
  }
  function fileList(files) { return el('div',{class:'file-list'},...files.map((file,index) =>
    el('div',{class:'file-row'},text('span',String(index+1),'file-number'),
      el('div',{},text('strong',file.file_name || 'Artwork'),text('small',fileSize(file.file_size)))))); }
  function ticketList(tickets, isPrinter) {
    if (!tickets.length) return [card(el('div',{class:'empty'},text('div','✓','empty-icon'),text('strong',isPrinter ? 'All caught up' : 'No tickets yet'),
      text('p',isPrinter ? 'New print requests will appear here.' : 'Your submitted requests will appear here.','muted')))];
    return tickets.map(ticket => el('article',{class:'card ticket'},
      el('div',{class:'ticket-head'},text('strong',`Ticket #${ticket.id}`),pill(ticket.status)),
      text('h3',`${ticket.files?.length || 1} ${(ticket.files?.length || 1) === 1 ? 'file' : 'files'} · ${ticket.file_name}`),
      text('p',`${ticket.size} · ${ticket.copies} ${ticket.copies === 1 ? 'copy' : 'copies'} · Due ${ticket.due_date}`),
      el('button',{class:'link',type:'button',text:'View ticket →',onClick:() => openTicket(ticket.id)})));
  }
  function renderRequester() {
    const d = current.draft;
    if (d?.step === 'file') {
      const files = d.data.files || [];
      const panel = card(text('h2','Add your files'),text('p','Send PDFs, PNGs, JPEGs, or other images as Files/Documents in the bot chat. They will stay at their original quality.','muted'));
      if (files.length) panel.append(fileList(files));
      panel.append(text('p',`${files.length} of 10 files added. The same size, paper, and number of copies will apply to every file.`,'hint'));
      const actions = el('div',{class:'actions'},btn('Add files in bot chat',openBot,'secondary'));
      if (files.length) actions.append(btn('Done uploading',async () => {
        if (busy) return; busy=true;
        try { current=await api({kind:'finish_upload'}); renderRequester(); }
        catch(e) { panel.querySelector('.inline-error')?.remove(); panel.append(note(e.message)); }
        finally { busy=false; }
      }));
      panel.append(actions);
      show(heading('PRINT REQUEST','Add your files','Send all the files for this ticket, then tap Done uploading.'),sectionTitle('Files'),panel);
      return;
    }
    if (d?.data?.file_uploaded) {
      draftValues = Object.fromEntries(['size','paper','copies','due_date','destination','purpose'].map(k => [k, draftValues[k] ?? String(d.data[k] ?? '')]));
      if (!draftValues.copies) draftValues.copies = '1';
      renderForm(); return;
    }
    show(heading('YOUR PRINT REQUESTS','Start a print request','Send PDFs or images as Files/Documents in the bot chat, then come back here.'),
      sectionTitle('Get started'),card(text('strong','Send your files'),text('p','You can put up to 10 files on one ticket. Use Telegram’s File/Document option to keep the original quality.','muted'),
        el('div',{class:'actions'},btn('Open bot chat',openBot))),
      sectionTitle('Your tickets'),...ticketList(current.tickets,false));
  }
  function exitRequesterPreview() {
    previewMode = false;
    draftValues = {};
    formStep = 0;
    renderDesk();
  }
  function previewHeader() {
    return el('div',{class:'preview-header'},
      el('button',{class:'back',type:'button',text:'← Back to printer desk',onClick:exitRequesterPreview}),
      text('p','Requester preview · sample files · no ticket will be created.','preview-label'));
  }
  function renderPreviewStart() {
    show(previewHeader(),heading('YOUR PRINT REQUESTS','Start a print request','Send PDFs or images as Files/Documents in the bot chat, then come back here.'),
      sectionTitle('Get started'),card(text('strong','Send your files'),
        text('p','You can put up to 10 files on one ticket. Use Telegram’s File/Document option to keep the original quality.','muted'),
        el('div',{class:'actions'},btn('Start sample request',renderPreviewUpload))),
      sectionTitle('Your tickets'),...ticketList([],false));
  }
  function renderPreviewUpload() {
    const files = previewDraft.data.files;
    show(previewHeader(),heading('PRINT REQUEST','Add your files','Send all the files for this ticket, then tap Done uploading.'),
      sectionTitle('Files'),card(text('h2','Add your files'),
        text('p','Send PDFs, PNGs, JPEGs, or other images as Files/Documents in the bot chat. They will stay at their original quality.','muted'),
        fileList(files),text('p',`${files.length} of 10 files added. The same size, paper, and number of copies will apply to every file.`,'hint'),
        el('div',{class:'actions'},btn('Done uploading',() => { formStep = 0; renderForm(); }))));
  }
  function startRequesterPreview() {
    if (current?.role !== 'printer') return;
    previewMode = true;
    draftValues = {copies:'1'};
    formStep = 0;
    renderPreviewStart();
  }
  const fields = {
    size: ['What size?','Pick a size or enter your own in inches.',''],
    paper: ['What paper?','Choose a material. Pick Other if you need something else.',''],
    copies: ['How many copies?','Enter a number from 1 to 10,000.','1'],
    due_date: ['When do you need it?','The printer will confirm the date.',''],
    destination: ['Where is it going?','','Front desk'],
    purpose: ['What is it for?','For example: event posters.','Event posters']
  };
  const sizeTemplates = [
    {name:'Poster',detail:'18 × 24 in',value:'18 x 24 in'},
    {name:'Wide poster',detail:'24 × 36 in',value:'24 x 36 in'}
  ];
  const paperOptions = [
    'Canvas Art paper (art painting canvas type material)',
    'Glossy Photo Paper',
    'Normal paper material',
    'Adhesive (Sticker) material',
    'Matte Polypropylene Banner roll (Banner material)'
  ];
  const oversizeMessage = 'One side must be 24 inches or less. If both sides are larger, split the artwork and make a ticket for each part.';
  function selectedSizeTemplate(value) {
    const lower = String(value || '').trim().toLowerCase();
    return sizeTemplates.find(item => lower === item.value.toLowerCase() || lower === item.name.toLowerCase());
  }
  function sizeError(value) {
    if (selectedSizeTemplate(value)) return '';
    const match = String(value || '').trim().match(/^(\d+(?:\.\d+)?)\s*[x×]\s*(\d+(?:\.\d+)?)\s*in$/i);
    if (!match) return 'Pick a size or enter width and height in inches.';
    const width = Number(match[1]), height = Number(match[2]);
    if (!Number.isFinite(width) || !Number.isFinite(height) || width <= 0 || height <= 0) return 'Both dimensions must be greater than zero.';
    if (width > 24 && height > 24) return oversizeMessage;
    return '';
  }
  function sizeTemplateField(label, help) {
    const wrapper = el('div',{class:'field size-field'});
    const hidden = el('input',{id:'size',type:'hidden',value:draftValues.size || ''});
    const options = el('div',{class:'size-options',role:'group','aria-label':'Print size templates'});
    const custom = el('div',{class:'custom-size'});
    const guidance = text('small','','size-guidance');
    const previous = String(draftValues.size || '');
    const oldCustom = previous.match(/^(\d+(?:\.\d+)?)\s*[x×]\s*(\d+(?:\.\d+)?)\s*in$/i);
    const widthInput = el('input',{id:'custom-width',type:'number',min:'0.01',step:'any',inputmode:'decimal',placeholder:'e.g. 20',value:oldCustom?.[1] || ''});
    const heightInput = el('input',{id:'custom-height',type:'number',min:'0.01',step:'any',inputmode:'decimal',placeholder:'e.g. 30',value:oldCustom?.[2] || ''});
    const customButton = el('button',{type:'button',class:'size-option','aria-pressed':'false'},text('strong','Custom size'),text('small','Enter width × height'));
    function clearError() { wrapper.querySelector('.error')?.remove(); wrapper.classList.remove('invalid'); hidden.classList.remove('invalid'); }
    function markSelected() {
      const selected = selectedSizeTemplate(draftValues.size);
      for (const option of options.querySelectorAll('button')) {
        const active = option === customButton ? !selected && custom.dataset.active === 'true' : option.dataset.value === selected?.value;
        option.classList.toggle('selected',active);
        option.setAttribute('aria-pressed',active ? 'true' : 'false');
      }
    }
    function updateCustom() {
      clearError();
      const width = widthInput.value.trim(), height = heightInput.value.trim();
      draftValues.size = width && height ? `${width} x ${height} in` : '';
      hidden.value = draftValues.size;
      const problem = sizeError(draftValues.size);
      guidance.textContent = problem || 'This size works.';
      guidance.className = `size-guidance${problem ? ' size-warning' : ''}`;
    }
    for (const item of sizeTemplates) {
      const option = el('button',{type:'button',class:'size-option','data-value':item.value,'aria-pressed':'false'},
        text('strong',item.name),text('small',item.detail));
      option.addEventListener('click',() => {
        draftValues.size = item.value;
        hidden.value = item.value;
        custom.hidden = true;
        custom.dataset.active = 'false';
        clearError();
        markSelected();
      });
      options.append(option);
    }
    customButton.addEventListener('click',() => {
      custom.hidden = false;
      custom.dataset.active = 'true';
      updateCustom();
      markSelected();
      widthInput.focus();
    });
    options.append(customButton);
    widthInput.addEventListener('input',updateCustom);
    heightInput.addEventListener('input',updateCustom);
    custom.append(el('div',{class:'custom-dimensions'},
      el('label',{},text('span','Width (inches)'),widthInput),
      el('label',{},text('span','Height (inches)'),heightInput)),guidance);
    custom.hidden = !!selectedSizeTemplate(previous) || !previous;
    custom.dataset.active = custom.hidden ? 'false' : 'true';
    if (!custom.hidden) updateCustom();
    wrapper.append(text('label',label),hidden,options,custom,
      text('div','One side must be 24 inches or less. If both sides are larger, make a ticket for each part.','size-limit'),
      text('small',help));
    markSelected();
    return wrapper;
  }
  function calendarField(label, help) {
    const wrapper = el('div',{class:'field calendar-field'});
    const input = el('input',{id:'due_date',type:'hidden',value:draftValues.due_date || ''});
    const selectedText = text('div','','calendar-selection');
    const monthLabel = text('strong','','calendar-month');
    const previous = el('button',{type:'button',class:'calendar-nav','aria-label':'Previous month',text:'‹'});
    const next = el('button',{type:'button',class:'calendar-nav','aria-label':'Next month',text:'›'});
    const grid = el('div',{class:'calendar-grid',role:'group','aria-label':'Choose a requested due date'});
    const chosen = /^\d{4}-\d{2}-\d{2}$/.test(draftValues.due_date || '') && draftValues.due_date >= dateToday() ? draftValues.due_date : '';
    if (!chosen) { draftValues.due_date = ''; input.value = ''; }
    const start = chosen && chosen >= dateToday() ? chosen : dateToday();
    let displayed = new Date(Number(start.slice(0,4)),Number(start.slice(5,7))-1,1);
    const formatDay = value => new Intl.DateTimeFormat(undefined,{weekday:'long',month:'long',day:'numeric',year:'numeric'}).format(value);
    function draw() {
      const year = displayed.getFullYear(), month = displayed.getMonth();
      const today = dateToday();
      monthLabel.textContent = new Intl.DateTimeFormat(undefined,{month:'long',year:'numeric'}).format(displayed);
      previous.disabled = `${year}-${String(month+1).padStart(2,'0')}` <= today.slice(0,7);
      grid.replaceChildren();
      for (const day of ['Mon','Tue','Wed','Thu','Fri','Sat','Sun']) grid.append(text('span',day,'calendar-weekday'));
      const offset = (new Date(year,month,1).getDay()+6)%7;
      for (let i=0;i<offset;i++) grid.append(el('span',{class:'calendar-spacer','aria-hidden':'true'}));
      const last = new Date(year,month+1,0).getDate();
      for (let day=1;day<=last;day++) {
        const iso = `${year}-${String(month+1).padStart(2,'0')}-${String(day).padStart(2,'0')}`;
        const date = new Date(year,month,day);
        const cell = el('button',{type:'button',class:`calendar-day${iso===draftValues.due_date?' selected':''}${iso===today?' today':''}`,
          'aria-label':formatDay(date),'aria-pressed':iso===draftValues.due_date?'true':'false',text:String(day)});
        cell.disabled = iso < today;
        cell.addEventListener('click',() => {
          draftValues.due_date = iso;
          input.value = iso;
          wrapper.querySelector('.error')?.remove();
          wrapper.classList.remove('invalid');
          selectedText.textContent = `Selected: ${formatDay(date)}`;
          draw();
          grid.querySelector('.calendar-day.selected')?.focus();
        });
        grid.append(cell);
      }
    }
    previous.addEventListener('click',() => {displayed=new Date(displayed.getFullYear(),displayed.getMonth()-1,1);draw();});
    next.addEventListener('click',() => {displayed=new Date(displayed.getFullYear(),displayed.getMonth()+1,1);draw();});
    selectedText.textContent = chosen ? `Selected: ${formatDay(new Date(Number(chosen.slice(0,4)),Number(chosen.slice(5,7))-1,Number(chosen.slice(8,10))))}` : 'Pick a date';
    wrapper.append(text('label',label),input,el('div',{class:'calendar'},
      el('div',{class:'calendar-toolbar'},previous,monthLabel,next),grid,selectedText),text('small',help));
    draw();
    return wrapper;
  }
  function fieldNode(key) {
    const [label, help, placeholder] = fields[key];
    if (key === 'size') return sizeTemplateField(label,help);
    if (key === 'paper') return paperDropdownField(label,help);
    if (key === 'due_date') return calendarField(label,help);
    const wrapper = el('div',{class:'field'});
    const input = key === 'purpose' ? el('textarea',{id:key,placeholder,value:draftValues[key] || ''}) :
      el('input',{id:key,type:key === 'copies' ? 'number' : 'text',
        ...(key === 'copies' ? {min:'1',max:'10000',step:'1'} : {}),
        placeholder,value:draftValues[key] || ''});
    input.addEventListener('input',() => { draftValues[key] = input.value; input.classList.remove('invalid'); wrapper.querySelector('.error')?.remove(); });
    wrapper.append(text('label',label),input);
    if (help) wrapper.append(text('small',help));
    return wrapper;
  }
  function paperDropdownField(label, help) {
    const wrapper = el('div',{class:'field paper-field'});
    const previous = String(draftValues.paper || '');
    const chosen = paperOptions.includes(previous) ? previous : previous ? 'other' : '';
    const hidden = el('input',{id:'paper',type:'hidden',value:previous});
    const select = el('select',{id:'paper-choice','aria-label':'Paper type'},
      el('option',{value:'',text:'Choose paper type'}),
      ...paperOptions.map(option => el('option',{value:option,text:option})),
      el('option',{value:'other',text:'Other — specify paper'}));
    select.value = chosen;
    const custom = el('input',{id:'paper-custom',type:'text',placeholder:'e.g. 250 gsm matte cardstock',value:chosen === 'other' ? previous : '',maxlength:'300','aria-label':'Specify paper type'});
    custom.hidden = chosen !== 'other';
    function sync() {
      custom.hidden = select.value !== 'other';
      draftValues.paper = select.value === 'other' ? custom.value.trim() : select.value;
      hidden.value = draftValues.paper;
      wrapper.querySelector('.error')?.remove();
      wrapper.classList.remove('invalid');
      hidden.classList.remove('invalid');
    }
    select.addEventListener('change',() => { sync(); if (select.value === 'other') custom.focus(); });
    custom.addEventListener('input',sync);
    wrapper.append(text('label',label),hidden,select,custom,text('small',help));
    return wrapper;
  }
  function validate(keys) {
    let first = null;
    for (const key of keys) {
      const value = String(draftValues[key] || '').trim();
      let error = '';
      if (key === 'size') error = sizeError(value);
      else if (!value) error = 'This answer is required.';
      else if (key === 'copies' && (!/^\d+$/.test(value) || Number(value) < 1 || Number(value) > 10000)) error = 'Enter a whole number from 1 to 10,000.';
      else if (key === 'due_date' && (!/^\d{4}-\d{2}-\d{2}$/.test(value) || value < dateToday())) error = 'Choose today or a future date.';
      else if (value.length > 300) error = 'Keep this under 300 characters.';
      const input = document.getElementById(key);
      input?.parentElement.querySelector('.error')?.remove();
      if (error && input) {
        input.classList.add('invalid');
        input.parentElement.classList.add('invalid');
        if (!(key === 'size' && input.parentElement.querySelector('.custom-size:not([hidden]) .size-warning'))) {
          input.parentElement.append(text('small',error,'error'));
        }
        first ||= key === 'due_date' ? input.parentElement.querySelector('.calendar-day:not(:disabled)') :
          key === 'size' ? input.parentElement.querySelector('.custom-size:not([hidden]) input') || input.parentElement.querySelector('.size-option') :
          key === 'paper' ? input.parentElement.querySelector('#paper-custom:not([hidden])') || input.parentElement.querySelector('#paper-choice') : input;
      }
    }
    first?.focus(); return !first;
  }
  function rememberFields() { Object.keys(fields).forEach(k => { const input = document.getElementById(k); if (input) draftValues[k] = input.value; }); }
  function renderForm() {
    const draft = previewMode ? previewDraft : current.draft;
    const revising = !!draft.ticket_id;
    const stepNames = ['File','Print details','Delivery','Review'];
    if (formStep === 3) return renderReview();
    const steps = el('div',{class:'steps'},...[0,1,2,3].map(i => el('span',{class:i <= formStep ? 'active' : ''})));
    const form = card(text('span',`STEP ${formStep+1} OF 4 · ${stepNames[formStep]}`,'eyebrow'),steps);
    let keys = [];
    if (formStep === 0) {
      form.append(fileList(draft.data.files || [draft.data]),el('div',{class:'notice'},'Make sure all files are here. Telegram may reduce photo quality if images are sent as photos.'),
        el('label',{class:'check-row'},el('input',{type:'checkbox',id:'file-confirm'}),text('span','Yes, these are the files I want printed.')));
    } else if (formStep === 1) {
      keys = ['size','paper','copies']; form.append(text('h2','Choose your print details'),
        fieldNode('size'),fieldNode('paper'),fieldNode('copies'));
    } else {
      keys = ['due_date','destination','purpose']; form.append(text('h2','Delivery details'),
        fieldNode('due_date'),fieldNode('destination'),fieldNode('purpose'));
    }
    const actions = el('div',{class:'actions'});
    if (formStep > 0) actions.append(btn('Back',() => { rememberFields(); formStep--; renderForm(); },'secondary'));
    actions.append(btn('Continue',() => {
      rememberFields();
      if (formStep === 0 && !document.getElementById('file-confirm').checked) {
        form.querySelector('.inline-error')?.remove(); form.insertBefore(note('Please confirm these are the right files.'),actions); return;
      }
      if (keys.length && !validate(keys)) return;
      formStep++; renderForm();
    }));
    form.append(actions);
    show(...(previewMode ? [previewHeader()] : []),heading('PRINT REQUEST',revising ? `Update ticket #${draft.ticket_id}` : 'Request a print','Answer a few questions about your print.'),
      sectionTitle('Your request',stepNames[formStep]),form);
  }
  function reviewRows(items) { return el('dl',{class:'review-list'},...items.map(([label,value]) => el('div',{},text('dt',label),text('dd',String(value || '—'))))); }
  function renderReview() {
    const d = previewMode ? previewDraft : current.draft;
    const rows = [['Size',draftValues.size],['Paper',draftValues.paper],['Copies',draftValues.copies],
      ['Needed by',draftValues.due_date],['Going to',draftValues.destination],['Used for',draftValues.purpose]];
    const confirm = el('input',{type:'checkbox',id:'details-confirm'});
    const form = card(text('span','STEP 4 OF 4 · REVIEW','eyebrow'),el('div',{class:'steps'},...[0,1,2,3].map(() => el('span',{class:'active'}))),
      text('h2','Check your answers'),text('p','The printer will review these files and details.','muted'),
      fileList(d.data.files || [d.data]),reviewRows(rows),el('label',{class:'check-row'},confirm,text('span','These files and details are correct.')));
    const actions = el('div',{class:'actions'},btn('Edit details',() => {formStep=1;renderForm();},'secondary'));
    if (previewMode) actions.append(btn('Finish preview',exitRequesterPreview));
    else actions.append(btn(d.ticket_id ? 'Resubmit ticket' : 'Send print request', async () => {
        form.querySelector('.inline-error')?.remove();
        if (!confirm.checked) { form.append(note('Please confirm that the details are correct.')); return; }
        if (busy) return; busy = true; actions.querySelectorAll('button').forEach(b => b.disabled=true);
        try {
          const result = await api({kind:'submit',...draftValues,confirm_file:true,confirm_details:true});
          draftValues={}; formStep=0;
          current = await api();
          show(heading('REQUEST SENT',`Ticket #${result.ticket.id}`,'The printer will review your request. You’ll get updates in the bot chat.'),
            sectionTitle('What happens next'),card(text('p','The printer will approve it or tell you what needs to change.','muted'),
              el('div',{class:'actions'},btn('View my tickets',renderRequester))));
        } catch(e) { form.append(note(e.message)); actions.querySelectorAll('button').forEach(b => b.disabled=false); }
        finally {busy=false;}
      }));
    form.append(actions); show(...(previewMode ? [previewHeader()] : []),heading('FINAL CHECK','Ready to send?',
      previewMode ? 'This is what requesters see before they send a ticket.' : 'Check your answers, then send your request.'),form);
  }
  function renderDesk() {
    previewMode = false;
    chosenTicket = null;
    show(heading('PRINTER TICKET DESK','Your print queue.','Review new requests, approve the details, and keep requesters updated.'),
      sectionTitle('Work left',`${current.open_count} open`),...ticketList(current.tickets,true),
      el('div',{class:'actions'},btn('Usage report',renderReport),btn('Refresh queue',async () => {try{await refresh();}catch(e){show(note(e.message));}},'secondary')),
      sectionTitle('Requester view'),card(text('p','Walk through the form with sample files. This preview will not create a ticket.','muted'),
        el('div',{class:'actions'},btn('Preview requester side',startRequesterPreview))));
  }
  function shortPaper(name) {
    return String(name || '').replace(/ \([^)]*\)/g, '').trim() || name || 'Paper';
  }
  function rangeToggle() {
    const group = el('div',{class:'range-toggle',role:'tablist','aria-label':'Report period'});
    [['month','This month'],['days30','Last 30 days'],['all','All time']].forEach(([id,label]) => {
      group.append(el('button',{type:'button',class:reportRange===id?'active':'',role:'tab',
        'aria-selected':reportRange===id?'true':'false',text:label,
        onClick:() => { reportRange = id; renderReport(); }}));
    });
    return group;
  }
  function kpiCard(label, value, hint) {
    return el('article',{class:'kpi'},text('span',label,'kpi-label'),text('strong',fmt(value),'kpi-value'),text('p',hint,'muted'));
  }
  function paperChart(rows) {
    if (!rows.length) return text('p','No collected tickets in this period.','muted');
    const max = Math.max(...rows.map(row => row.prints), 1);
    return el('div',{class:'bar-chart',role:'img','aria-label':'Paper used by prints'},
      ...rows.map(row => {
        const pct = Math.max(8, Math.round(row.prints / max * 100));
        return el('div',{class:'bar-row'},
          text('div',shortPaper(row.paper),'bar-label'),
          el('div',{class:'bar-track'},
            el('div',{class:'bar-fill',style:`width:${pct}%`,'aria-hidden':'true'}),
            text('span',fmt(row.prints),'bar-value')));
      }));
  }
  function columnChart(weeks) {
    if (!weeks.length) return text('p','No ticket activity in this period.','muted');
    const max = Math.max(1, ...weeks.flatMap(week => [week.submitted, week.collected]));
    const width = Math.max(320, weeks.length * 42);
    const height = 168, padL = 8, padR = 8, padB = 28;
    const innerH = height - 8 - padB;
    const groupW = innerW / weeks.length;
    const barW = Math.max(4, Math.min(12, groupW * 0.32));
    const svg = svgEl('svg',{viewBox:`0 0 ${width} ${height}`,class:'column-chart',role:'img',
      'aria-label':'Tickets submitted and collected by week'});
    svg.append(svgEl('line',{x1:String(padL),x2:String(width-padR),y1:String(height-padB),y2:String(height-padB),
      stroke:'#c5d4c9','stroke-width':'1'}));
    weeks.forEach((week, index) => {
      const gx = padL + index * groupW + groupW / 2;
      const submittedH = week.submitted / max * innerH;
      const collectedH = week.collected / max * innerH;
      svg.append(svgEl('rect',{x:String(gx - barW - 1.5),y:String(height-padB-submittedH),width:String(barW),
        height:String(Math.max(submittedH,0)),fill:'#8eb9a0',rx:'2'}));
      svg.append(svgEl('rect',{x:String(gx + 1.5),y:String(height-padB-collectedH),width:String(barW),
        height:String(Math.max(collectedH,0)),fill:'#1c7159',rx:'2'}));
      svg.append(svgEl('text',{x:String(gx),y:String(height-10),'text-anchor':'middle','font-size':'9',
        fill:'#5d6e68'}, week.label));
    });
    return el('div',{class:'chart-frame'},svg,
      el('div',{class:'chart-legend'},
        el('span',{class:'legend-item'},el('i',{class:'swatch submitted'}),text('span','Submitted')),
        el('span',{class:'legend-item'},el('i',{class:'swatch collected'}),text('span','Collected'))));
  }
  function sizeChart(rows) {
    if (!rows.length) return text('p','No collected prints to group by size.','muted');
    return paperChart(rows.map(row => ({paper: row.size, prints: row.prints})));
  }
  function statusMix(rows, statuses) {
    if (!rows.length) return text('p','No tickets yet.','muted');
    const total = Math.max(1, rows.reduce((sum, row) => sum + row.count, 0));
    return el('div',{class:'status-mix','aria-label':'Tickets by status'},
      ...rows.map(row => {
        const meter = el('progress',{max:'100',value:String(Math.round(row.count / total * 100))});
        meter.setAttribute('aria-label', `${statuses?.[row.status] || row.status}: ${row.count}`);
        return el('div',{class:'status-mix-row'},
          el('div',{},text('div',statuses?.[row.status] || row.status),meter),
          text('strong',fmt(row.count)));
      }));
  }
  function renderReport() {
    const report = current.report?.[reportRange] || {collected:0,prints:0,open:0,closed:0,paper:[],weeks:[],sizes:[],statuses:[]};
    const nodes = [];
    if (current.role === 'printer') {
      nodes.push(el('div',{class:'detail-top'},el('button',{class:'back',type:'button',text:'← Back to ticket desk',onClick:renderDesk})));
    }
    nodes.push(
      heading('USAGE REPORT','Tickets and paper used.','Collected work in the selected period. Open tickets show the current queue.'),
      rangeToggle(),
      el('div',{class:'kpi-grid'},
        kpiCard('Collected', report.collected, 'Tickets marked collected'),
        kpiCard('Prints', report.prints, 'Copies × files on collected tickets'),
        kpiCard('Open', report.open, 'Still in the printer queue'),
        kpiCard('Closed', report.closed, 'Closed without collection')),
      sectionTitle('Paper used','Prints'),
      card(paperChart(report.paper || [])),
      sectionTitle('Tickets over time'),
      card(columnChart(report.weeks || [])),
      sectionTitle('Size mix','Prints'),
      card(sizeChart(report.sizes || [])),
      sectionTitle('Status mix','All tickets'),
      card(statusMix(report.statuses || [], current.statuses || {})));
    show(...nodes);
  }
  async function openTicket(id) {
    try { const result = await api(null,`?ticket_id=${encodeURIComponent(id)}`); chosenTicket=result.ticket; renderTicket(); }
    catch(e) { show(note(e.message),btn('Back',current.role==='printer' ? renderDesk : renderRequester,'secondary')); }
  }
  function renderTicket() {
    const t = chosenTicket, printer = current.role === 'printer';
    const info = card(el('div',{class:'ticket-head'},text('strong',`Ticket #${t.id} · ${t.files?.length || 1} ${(t.files?.length || 1) === 1 ? 'file' : 'files'}`),pill(t.status)),
      fileList(t.files || [t]),
      el('hr',{class:'divider'}),reviewRows([['Size',t.size],['Paper',t.paper],['Copies',t.copies],['Requested due',t.due_date],
        ['Destination',t.destination],['Purpose',t.purpose],...(t.source ? [['Source',t.source]] : [])]));
    info.classList.add('ticket-detail');
    if(t.return_reason) info.append(el('div',{class:'status-callout'},text('strong','Reason for return'),text('p',t.return_reason)));
    if(t.estimated_completion) info.append(el('div',{class:'status-callout'},text('strong','Printer estimate'),text('p',t.estimated_completion)));
    if(t.pickup_details) info.append(el('div',{class:'status-callout'},text('strong','Collection'),text('p',t.pickup_details)));
    const content = [el('div',{class:'detail-top'},el('button',{class:'back',type:'button',text:'← Back',onClick:printer ? renderDesk : renderRequester}),
      text('h2',`Ticket #${t.id}`,'detail-title')),info];
    if (printer) {
      const actionCard = card(text('h2','Next action'),text('p','Changes will be sent to the requester in Telegram.','muted'));
      const actions = el('div',{class:'small-actions'});
      if(t.status === 'pending') {
        actions.append(btn('Approve',() => renderAction('approve'),''),btn('Return with reason',() => renderAction('return'),'danger'));
      } else if(['approved','printing','printed'].includes(t.status)) actions.append(btn('Ready for collection',() => renderAction('ready')));
      else if(t.status === 'ready') actions.append(btn('Mark collected',() => renderAction('collected')));
      if(actions.children.length) actionCard.append(actions);
      else actionCard.append(text('p','No further action is needed.','muted'));
      actionCard.append(el('hr',{class:'divider'}),btn('Send all files to my Telegram chat',async () => {
        if(busy)return;busy=true;
        try{const result=await api({kind:'send_file',ticket_id:t.id});actionCard.append(note(`${result.file_count} original file(s) sent to your Telegram chat.`,'success'));}
        catch(e){actionCard.append(note(e.message));}finally{busy=false;}
      },'ghost'));
      content.push(sectionTitle('Manage this ticket'),actionCard);
    } else if(t.status==='returned') {
      content.push(card(text('strong','This request needs changes'),text('p','Use the bot chat to revise the request and upload a replacement file if needed.','muted'),
        el('div',{class:'actions'},btn('Open bot chat',openBot))));
    }
    show(...content);
  }
  function renderAction(action) {
    const labels = {approve:['Approve request','When can you finish it?','For example: Thursday at 3 pm'],return:['Return request','Tell the requester exactly what to fix.','For example: Please upload a higher resolution file'],
      ready:['Ready for collection','Where and when should they collect it?','For example: Front desk, weekdays after 4 pm'],collected:['Mark collected','Confirm the requester has collected it.']};
    const [title,help,placeholder] = labels[action];
    const needsDetail = ['approve','return','ready'].includes(action);
    const input = needsDetail ? el('textarea',{id:'action-detail',placeholder}) : null;
    const panel = card(text('h2',title),text('p',help,'muted'));
    if(input) panel.append(el('div',{class:'field'},text('label',action==='approve'?'Estimated completion':action==='return'?'Reason for return':'Pickup details'),input,
      text('small','This message will be sent to the requester. Be specific.')));
    const actions = el('div',{class:'actions'},btn('Cancel',renderTicket,'secondary'),btn('Confirm',async () => {
      panel.querySelector('.inline-error')?.remove();
      const detail = input?.value.trim();
      if(needsDetail && (!detail || detail.length>500)){panel.append(note('Enter a clear answer between 1 and 500 characters.'));return;}
      if(busy)return;busy=true;actions.querySelectorAll('button').forEach(b=>b.disabled=true);
      try{const result=await api({kind:'action',action,ticket_id:chosenTicket.id,...(needsDetail?{detail}:{})});
        chosenTicket=result.ticket;current=await api();renderTicket();}
      catch(e){panel.append(note(e.message));actions.querySelectorAll('button').forEach(b=>b.disabled=false);}finally{busy=false;}
    }));
    panel.append(actions);
    show(el('div',{class:'detail-top'},el('button',{class:'back',type:'button',text:'← Back',onClick:renderTicket}),
      text('h2',`Ticket #${chosenTicket.id}`,'detail-title')),panel);
  }
  async function start() {
    tg?.ready();tg?.expand();
    if(!tg?.initData) {show(heading('PRINT DESK','Open from Telegram.','For a private, secure session, open this Mini App from the Print Desk bot.'),
      card(el('div',{class:'actions'},btn('Open bot chat',openBot))));return;}
    try{await refresh();}catch(e){show(heading('PRINT DESK','Could not open.','Please reopen this app from the bot chat.'),card(note(e.message),
      el('div',{class:'actions'},btn('Try again',start,'secondary'))));}
  }
  start();
})();
