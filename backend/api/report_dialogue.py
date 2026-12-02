"""Resolve a report reference against visible revisions in an anchored conversation."""
import re

from . import question_requests as requests, report_events

BACK = re.compile(r'아까|이전|처음|첫\s*번째|원본|원래|방금|최근|복사본|앞서|작성\s*중|돌아가|previous|original|first draft|earlier|copy of', re.I)
FORM = re.compile(r'보고서|초안|리포트|보고|복사본|원본|하던\s*(?:거|것)|draft|report', re.I)
FIRST = re.compile(r'처음|첫\s*번째|원본|original|first', re.I)
LATEST = re.compile(r'마지막|최근|방금|latest|most recent', re.I)
CLOCK_REPLY = re.compile(r'\s*(?:그건\s*|바로\s*)?(.{1,28}?)(?:\s*(?:시각|시간))?\s*(?:말이야|입니다|이요|이야|이었어|이에요|예요|요)?[.!? ]*', re.I)
LABELS = {'daily':'일일 운항', 'voyage':'항차 실적', 'fuel':'연료 검토', 'arrival':'입항', 'departure':'출항', 'free':'자유 작성'}


def event_reply(q, prior):
    pending = prior.get('pendingReportClock')
    if not pending or report_events.CLOCK.search(q):
        return q
    reply = CLOCK_REPLY.fullmatch(q)
    if reply:
        for name, pattern in report_events.ROLES.items():
            name_text=reply[1].strip()
            if re.fullmatch(pattern, name_text, re.I) or (name=='unberth' and name_text.lower()=='unberthing'):
                return f"{name} {pending}" if name in ('sosp','eosp','eta') else (
                    ('이안' if name=='unberth' else '접안') + ' ' + pending)
    return q


def target(ctx, q, prior, requested):
    """Return the intended wording, the answer supplying the draft, and an optional clarification."""
    pending = prior.get('pendingReportChoice', {})
    selection = re.fullmatch(r'\s*(\d+|첫|두|세|네|first|second|third)(?:\s*번(?:째)?)?(?:이요|요)?[.! ]*', q,re.I)
    retry = bool(selection and pending.get('question'))
    if retry:
        q = pending['question']
    reference = QUOTES.sub('', q)
    if (not retry and requested) or not prior or not BACK.search(reference) or not FORM.search(reference):
        return q, prior, None
    cid = ctx.body.get('conversationId')
    anchor = (ctx.body.get('context') or {}).get('previousQueryId')
    if not cid or not anchor:
        return q, prior, None
    # A metric later in the question (e.g. fuel consumption) is not the referenced form.
    noun=re.search(r'보고서|리포트|초안|\breport\b|\bdraft\b',reference,re.I)
    kind=requests.report_kind(reference[:noun.end()] if noun else reference)
    explicit_typed = kind != 'free'
    copies = bool(re.search(r'복사본|copied draft',reference,re.I))
    if not explicit_typed and not FIRST.search(reference) and not copies:
        return q, prior, None
    rows = ctx.db.all("""WITH revisions AS (
        SELECT q.response, q.id, q.created_at,
            COALESCE(q.response->'reportDraft'->>'draftKey',q.id) AS family
        FROM queries q JOIN query_owner o ON o.id=q.id JOIN queries a ON a.id=%s
        WHERE o.owner=%s AND COALESCE(q.response->>'conversationId',q.id)=%s
          AND (q.created_at,q.id)<=(a.created_at,a.id) AND q.response->'reportDraft' IS NOT NULL
    ), ranked AS (
        SELECT response,id,created_at, MIN(created_at) OVER (PARTITION BY family) AS started,
          ROW_NUMBER() OVER (PARTITION BY family ORDER BY created_at DESC,id DESC) AS seq
        FROM revisions
    ) SELECT response,created_at FROM ranked WHERE seq=1 ORDER BY started,id""",(anchor,ctx.user['id'],cid))
    options = [r['response'] for r in rows if ctx.db.can_read_answer(ctx.user,r['response'])
               and (not explicit_typed or r['response']['reportDraft']['kind']==kind)
               and (not copies or r['response']['reportDraft'].get('parentDraftKey'))]
    en = ctx.body.get('language')=='en' or not re.search('[가-힣]',q)
    current = prior.get('reportDraft') or prior.get('reportContext') or {}
    if re.search(r'원본|original',reference,re.I) and current.get('parentDraftKey') and not copies and not retry:
        options = [a for a in options if (a['reportDraft'].get('draftKey') or a['id'])==current['parentDraftKey']]
    if not options:
        return q, {}, {'notice':'No matching draft in this conversation.' if en else '이 대화에서 해당하는 초안을 찾지 못했습니다.'}
    if retry:
        ordinal=selection[1].lower()
        words={'첫':1,'두':2,'세':3,'네':4,'first':1,'second':2,'third':3}
        index=(int(ordinal) if ordinal.isdigit() else words[ordinal])-1
        keys = pending.get('choices', [])
        if 0 <= index < len(keys):
            chosen = next((a for a in options if (a['reportDraft'].get('draftKey') or a['id']) == keys[index]), None)
            if chosen:
                return q, chosen, None
    elif FIRST.search(reference):
        return q, options[0], None
    elif len(options)==1:
        return q, options[0], None
    elif LATEST.search(reference):
        newest=max((r for r in rows if r['response'] in options),key=lambda r:r['created_at'])
        return q, newest['response'], None
    labels=[]
    keys=[]
    for number, answer in enumerate(options,1):
        draft=answer['reportDraft']
        labels.append(f"{number}. {draft['kind'] if en else LABELS.get(draft['kind'],draft['kind'])}")
        keys.append(draft.get('draftKey') or answer['id'])
    return q, {}, {'notice':('Choose a draft by number. ' if en else '어느 초안인지 번호로 알려 주세요. ')+' / '.join(labels),
                   'pendingReportChoice':{'question':q,'choices':keys}}


QUOTES = re.compile(r'''"([^"]*)"|“([^”]*)”|‘([^’]*)’|'([^']*)' ''',re.X)
MONTHS = 'January February March April May June July August September October November December'.split()
EN_MONTH = '|'.join(m+'|'+m[:3] for m in MONTHS)
DAY = re.compile(rf'\d{{4}}-\d\d-\d\d|(?:\d{{1,2}}\s*월\s*)?\d{{1,2}}\s*일|(?:{EN_MONTH})\s+\d{{1,2}}\b',re.I)
METRICS = {'distance':r'거리|해리|몇\s*마일|distance|nautical miles','fuel':r'연료|기름|fuel',
           'co2':r'배출|탄소|CO[₂2]|emission','count':r'몇\s*(?:건|개)|how many records'}
QUESTION = re.compile(r'얼마|몇\s*(?:톤|건|해리|마일)|알려|보여|확인해|어떻게\s*돼|합계|총합|계산|how|what|show|total',re.I)
PREVIEW = re.compile(r'가정|뺀다면|빼면|뺐을\s*때|없이\s*계산|미리\s*보|what if|what would|without',re.I)
DAY_DROP = re.compile(r'빼|뺀|뺐|제외|제거|없이|exclude|omit|without|remove|drop',re.I)
DAY_RESTORE = re.compile(r'다시\s*(?:집계에?\s*|계산에?\s*)?(?:포함|넣)|도로\s*넣|복구|되살|살려|restore|reinstate|add back',re.I)
MEMO = re.compile(r'비고|메모|특이\s*사항|remarks?|notes?',re.I)
PRESERVE = re.compile(r'^.{0,7}(?:유지|그대로|건드리지|바꾸지|보존)|^.{0,7}unchanged',re.I)


def copy_material(q):
    return bool(re.search(r'(?:선박|기간|비고|자료|기록|ship|records?).{0,32}(?:그대로|유지|unchanged)|같은\s*(?:자료|기록)|same (?:records|data)',q,re.I))


def literal_changes(q, ctx):
    """Identify explicit operands outside quotes. All writes go through apply_changes."""
    masked = QUOTES.sub(lambda m:' '*len(m[0]),q)
    metrics = [k for k,p in METRICS.items() if re.search(p,masked,re.I)] if QUESTION.search(masked) else []
    changes = []
    protected = set()
    def put(field,op,text):
        value = {'field':field,'op':op,'text':text}
        if value not in changes:
            changes.append(value)
    preview = bool(metrics and PREVIEW.search(masked))
    preserve_draft = bool(re.search(r'초안.{0,5}(?:그대로|수정하지|변경하지)|do not change (?:my|the) draft',masked,re.I))
    # Bound operands to their clauses, retaining verb-object order and comma-separated dates.
    for span in re.finditer(r'(?:(?![;。\n]|(?<!\d)\.(?!\d)|,\s*(?=[가-힣A-Za-z])|(?<=고)\s+(?=(?:비고|메모|제목|\d{1,2}일))).)+',masked):
        clause=span[0]
        days=list(DAY.finditer(clause))
        edge=re.search(r'첫\s*날|마지막\s*(?:날|일자|하루)|first day|last day',clause,re.I)
        if edge and DAY_DROP.search(clause) and not re.search(r'빼지|제외하지|do not|don.t',clause,re.I):
            put('period','exclude',edge[0])
        if days and (DAY_DROP.search(clause) or DAY_RESTORE.search(clause)):
            if re.search(r'빼지\s*(?:마|말)|제외하지|do not exclude',clause,re.I):continue
            # "22~25일 제외" is a range, never silently exclude just its last day.
            if re.search(r'~|～|부터|through|\bto\b',clause,re.I):
                continue
            op='restore' if DAY_RESTORE.search(masked) and (DAY_RESTORE.search(clause) or len(list(DAY.finditer(masked)))==1) else 'exclude'
            for day in days:put('period',op,day[0])
        elif len(days)==1 and re.search(r'하루만|당일로?만|일\s*것만|하루치로',clause):
            put('period','only',days[0][0])
        elif len(days)==1 and re.search(r'종료일|시작일',clause) and not metrics:
            put('period','start' if '시작일' in clause else 'end',days[0][0])
        if match:=re.search(r'(?:제목|이름)(?:을|은|만|:)?\s*(.+?)(?:으로|로)\s*(?:바꾸|바꿔|고쳐|수정|변경|해)',q[span.start():span.end()]):
            value=match[1].strip(' “\"‘’”')
            if value:put('title','set',value)
        memo=MEMO.search(clause)
        if memo:
            tail=clause[memo.end():]
            raw=q[span.start()+memo.end():span.end()]
            if re.search(r'append',clause,re.I) and (quoted:=QUOTES.search(q[span.start():span.end()])):
                put('note','append',next(v for v in quoted.groups() if v is not None))
            elif PRESERVE.search(tail):
                protected.add('note')
            elif re.search(r'비워|공란|지워|clear|(?:비고|메모)(?:란|를|만|는|은|[ ]|내용)*삭제',clause,re.I):
                put('note','clear',memo[0])
            elif quoted:=QUOTES.search(raw):
                literal=next(v for v in quoted.groups() if v is not None)
                if literal:put('note','append' if re.search(r'추가|덧붙|append',clause,re.I) else 'set',literal)
    if not any(c['field']=='period' for c in changes) and DAY_RESTORE.search(masked) and len(list(DAY.finditer(masked)))==1:
        put('period','restore',DAY.search(masked)[0])
    if 'note' in protected and (line:=re.search(r'(?:다음|새)\s*줄에\s+([^.!?]+)',q)):
        protected.remove('note')
        put('note','append',line[1].strip())
    language=requests.language_request(masked)
    switch=re.search(r'(?:draft |report )?language to (English|Korean)',masked,re.I)
    if switch:
        put('language','set',switch[1])
    if language and re.search(r'바꿔|변경|전환|switch|change',masked,re.I):
        lang=re.search(r'영어|영문|English' if language=='en' else r'국문|한국어|한글|Korean',masked,re.I)
        if lang:put('language','set',lang[0])
    if re.search(r'선박.{0,28}(?:바꿔|변경|정정)|same dates|거였어',masked,re.I):
        mention=masked
        if split:=re.search(r'아니라|아니고',masked):
            mention=masked[split.end():]
        elif split:=re.search(r'instead of',masked,re.I):
            mention=masked[:split.start()]
        mention=re.sub(r'(\d)(?:이?야|이요|입니다)(?=[\s.!?,]|$)', r'\1', mention)
        named=requests.named_ships(mention,ctx.db.ships())
        if len(named)==1:
            put('ship','set',named[0]['name'])
    if re.search(r'근거|문서|지침|절차|source|document',masked,re.I):
        for a,b,doc in requests.document_matches(masked,ctx.db.documents(ctx.user)):
            tail=masked[b:]
            if re.match(r'(?:만|\s+only)',tail,re.I) or re.search(r'keep only.{0,30}$',masked[:a],re.I):
                put('document','only',masked[a:b])
            elif re.match(r'.{0,7}(?:제외|빼)',tail):
                put('document','exclude',masked[a:b])
    return changes,protected,metrics,preview,preserve_draft
