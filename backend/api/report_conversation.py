"""Prepare report revisions from an owned conversation. Saving a report stays in the editor."""
import re
from copy import deepcopy
from datetime import date, timedelta
from uuid import uuid4

from . import question_requests as req, report_dialogue, report_events, report_plan
from .question_intent import date_slots


def matches(pattern, text):
    return re.search(pattern, text, re.I)


REUSE = r'직전\s*답변에서\s*인용|조회된\s*내역|앞에\s*나온\s*표|상위\s*(?:[가-힣]+|\d+)\s*건만|인용된\s*구절|산출된\s*수치|이\s*중|화면에\s*보이는|위에\s*나온|이\s*(?:두|세|네|몇)\s*건|그\s*수치|직전에\s*인용|계산기에서\s*나온|목록의|아까\s*산출|이걸(?:로| 가지고|\s+(?:보고서|초안))|그걸(?:로| 가지고|\s+(?:보고서|초안))|이것으로|그것으로|방금|앞서|위\s*(?:내용|결과|기록)|(?:같은|동일한|이|그|해당|위의)\s*(?:자료|내용|결과|답변|기록|계산)|previous (?:answer|result)|(?:same|these|those|this|that) (?:data|results?|records?|calculation)|use (?:this|that|them)'
NOTE = r'(?:특이\s*사항|비고|메모|remarks?|notes?)'
DROP = r'빼|제외|제거|삭제|빼고|exclude|remove|omit|drop'
LAST = r'맨\s*끝\s*하루|마지막\s*(?:날|일자|하루)|끝\s*날|last day'
FIRST = r'첫\s*날|first day'
RESTORE = r'다시\s*(?:집계|계산)에?\s*넣|도로\s*넣|다시\s*(?:포함|넣)|복구|되살|restore|reinstate|add back'
WHEN = r'\d{1,2}\s*일|\d{4}-\d\d-\d\d'
REPORT = r'초안|보고서|리포트|\bdraft\b|\breport\b'


def note_text(q):
    start = matches(NOTE + r'(?:란)?(?:에는|에|은|는|를|을|만)?\s*[:=]?\s*', q)
    if not start:
        return None
    prefix=q[:start.start()].strip()
    before=matches(r'(?:^|[,.]\s*)(.+?)(?:라고|\s*문구를|[을를]\s*기존)\s*$',prefix)
    if before:return before[1].strip()
    text = q[start.end():].strip()
    text=re.split(r',\s*(?=종료일|시작일|기간|제목|양식)',text)[0]
    text=re.sub(r'^의?\s*.*?문구를\s*|^살리고\s*','',text) if '문구를' in text or text.startswith('살리고') else text
    text=re.sub(r'(?:이?라고)\s*한\s*줄\s*덧붙.*$', '',text)
    text=re.sub(r'도\s*(?=덧붙|기록|적어)',' ',text)
    text=re.sub(r'\s*(?:으?로)?\s*(?:교체해|덧붙여|기록\s*부탁|적어\s*줘).*$', '',text)

    if matches(r'^(?:비워|삭제|제거|빼\s*줘|지워|없애|remove|clear)',text):
        return None
    quoted = matches(r"""^["“‘'](.+?)["”’']""", text)
    if quoted:
        return quoted[1].strip()
    text = re.split(r'\s*(?:[이]?라고|[으]?로)?\s*(?:추가|기재|기록|입력|넣어|적어|남겨|바꿔|고쳐|수정|변경|작성)(?:해|하|줘|주|요|\s|$)', text, maxsplit=1)[0]
    return text.strip(' .,:;') or None


def selected_records(ctx, draft):
    ids = set(draft.get('recordIds', []))
    return [r for r in ctx.db.ship_records(draft['shipId']) if r['id'] in ids] if ids and draft.get('shipId') else []


def active(ctx, prior, q):
    seed = prior.get('reportDraft') or prior.get('reportContext')
    if not seed and prior and matches(r'(?:아까|이전|방금|작성\s*중인|앞서).{0,14}(?:초안|보고서|하던\s*(?:거|것))|previous draft', q):
        # previous_answer has already validated that this anchor belongs to this user and conversation.
        cid = ctx.body['conversationId']
        row = ctx.db.one("""SELECT q.response FROM queries q JOIN query_owner o ON o.id=q.id
            JOIN queries a ON a.id=%s WHERE o.owner=%s AND COALESCE(q.response->>'conversationId',q.id)=%s
            AND (q.created_at,q.id)<=(a.created_at,a.id) AND q.response->'reportDraft' IS NOT NULL
            ORDER BY q.created_at DESC,q.id DESC LIMIT 1""",
            (ctx.body['context']['previousQueryId'],ctx.user['id'],cid))
        earlier = (row or {}).get('response') or {}
        if earlier and hasattr(ctx.db,'can_read_answer') and not ctx.db.can_read_answer(ctx.user,earlier):
            return None
        seed = earlier.get('reportDraft')
    if seed and seed.get('sources'):
        readable = {d['id'] for d in ctx.db.documents(ctx.user) if d.get('active',True)}
        if not set(seed['sources']) <= readable:
            return None
    return seed


def update_period(q, draft):
    values = draft['values']
    start, end = values.get('start'), values.get('end')
    if matches(RESTORE,q):
        ref=start or end
        if not ref:raise ValueError('period')
        excluded=set(draft.get('excludedDates',[]))
        periods=date_slots(q,default_year=int(ref[:4]),default_month=int(ref[5:7]))[1]
        dates={p.start for p in periods if p.start==p.end}
        if not dates and len(excluded)==1:
            dates=excluded.copy()
        if not dates or not dates<=excluded:
            raise Clarification('복구할 기록의 날짜를 지정해 주세요.','Which excluded date should be restored?')
        for day in sorted(dates):
            restore_date(draft,day)
        return
    if matches(FIRST+'|'+LAST,q) and matches(DROP,q):
        if not end:
            raise ValueError
        trimmed=set(draft.get('trimmedDates',[]))
        if matches(LAST,q):
            trimmed.add(end)
            end=(date.fromisoformat(end)-timedelta(days=1)).isoformat()
        if matches(FIRST,q) and start:
            trimmed.add(start)
            start=(date.fromisoformat(start)+timedelta(days=1)).isoformat()
        draft['trimmedDates']=sorted(trimmed)
        draft['excludedDates']=sorted(set(draft.get('excludedDates',[]))|trimmed)
    else:
        is_start = bool(matches(r'부터|시작|starting|from',q))
        ref = (start if is_start else end) or start or end
        _, periods = date_slots(q, default_year=int(ref[:4]) if ref else None,
                                default_month=int(ref[5:7]) if ref else None)
        if len(periods)!=1:
            raise ValueError
        p = periods[0]
        if matches(DROP,q):
            if p.start!=p.end or not start or not end or not start<=p.start<=end:
                raise ValueError
            draft['excludedDates']=sorted({*draft.get('excludedDates',[]),p.start})
            return
        if p.start != p.end:
            start,end = p.start,p.end
        elif is_start and not matches(r'까지|종료|through|until',q):
            start = p.start
        elif matches(r'까지|종료|마감|끝\s*(?:날짜|일자)|through|until|end',q):
            end = (date.fromisoformat(p.end)-timedelta(days=1)).isoformat() if matches(r'전날\s*까지',q) else p.end
        elif draft['kind']=='daily' or matches(r'하루만|당일만|일만|only',q):
            start,end = p.start,p.end
        else:
            raise ValueError
    if not start or not end or date.fromisoformat(start)>date.fromisoformat(end):
        raise ValueError
    values.update(start=start,end=end)


def restore_date(draft,day):
    days=set(draft.get('excludedDates',[]))
    if day not in days:
        raise Clarification('앞서 제외한 날짜를 지정해 주세요.','Specify a previously excluded date.')
    values=draft['values']
    trimmed=set(draft.get('trimmedDates',[]))
    if day in trimmed:
        adjacent=timedelta(days=1)
        if date.fromisoformat(day)+adjacent==date.fromisoformat(values['start']):
            values['start']=day
        elif date.fromisoformat(day)-adjacent==date.fromisoformat(values['end']):
            values['end']=day
        elif not values['start']<=day<=values['end']:
            raise ValueError('period')
        draft['trimmedDates']=sorted(trimmed-{day})
    elif not values['start']<=day<=values['end']:
        raise ValueError('period')
    draft['excludedDates']=sorted(days-{day})


def refresh_records(ctx, draft):
    if not draft.get('shipId'):
        return
    vals = draft['values']
    base = draft.get('baseRecordIds')
    allowed = set(base) if base is not None else None
    excluded = set(draft.get('excludedDates',[]))
    draft['recordIds'] = [r['id'] for r in ctx.db.ship_records(draft['shipId'])
                          if (allowed is None or r['id'] in allowed) and r['date'] not in excluded
                          and (not vals.get('start') or vals['start']<=r['date'])
                          and (not vals.get('end') or vals['end']>=r['date'])]


def followup(ctx,q,prior,requested):
    """Return answer fields or let independent questions continue through normal routing."""
    if matches(r'하지\s*마|지\s*말|지\s*마|do not|don.t',q):
        return None
    memo = matches(NOTE,q)
    period = matches(WHEN+'|'+LAST+'|'+FIRST+'|'+RESTORE,q)
    read = matches(r'얼마|몇\s*(?:건|개|해리)|어떻게\s*돼|알려|보여|확인해|인가요|맞[아나]|what|how (?:many|far|much)',q)
    copying = requested and matches(REUSE,q)
    language = req.language_request(q)
    change = matches(RESTORE+r'|바꿔|변경|수정|추가|넣어|고쳐|제외|빼|삭제|교체|정정|부터|까지|덧붙|붙여|남겨|적어|기록\s*부탁|비워|add|change|replace|remove|exclude|through|until',q)
    title = matches(r'(?:보고서\s*|초안\s*)?(?:제목|이름)(?:을|은|:)?\s*',q)
    seed=prior.get('reportDraft') or prior.get('reportContext') or {}
    try:
        event_values=report_events.literal_fields(q,seed.get('kind'),seed.get('values')) if seed else {}
    except ValueError:
        event_values={}
    editing = (change and (memo or period or title or language or event_values or matches(REPORT,q))) or (title and (language or matches(r'해\s*줘',q))) or (language and matches(r'부탁',q)) or (memo and matches(r'[:=]',q))
    if (requested and not copying) or not (copying or editing or read or event_values):
        return None
    if read and not copying and not editing and not matches(r'보고서|초안|현재|지금|이번|이\s*(?:기간|기록)|draft|current',q):
        return None
    if read and not copying and not matches(r'연료|배출량|fuel|emissions|거리|기록.{0,6}(?:건|개)|기간|distance|records|period',q):
        return None
    if not copying and matches(r'규정|법령|조회해|검색해|운항\s*기록\s*중|HAE\s*\d+',q) and not matches(REPORT,q):
        return None
    original = active(ctx,prior,q)
    if not original:
        return None
    draft = deepcopy(original)
    en = (req.language_request(q) or draft.get('language') or 'ko')=='en'

    def clarify(ko='기간은 시작일·종료일 또는 “27일까지”, 비고는 추가할 문구를 알려 주세요.',
                eng='Specify a start and end date, an end date, or the text to add to remarks.'):
        return {'reportContext':original,'notice':eng if en else ko}

    if read and not copying and not matches(r'바꿔|수정해|변경해|추가해|빼\s*줘',q):
        metrics=['period','count']
        metrics.extend(k for k,p in [('distance',r'거리|distance|nautical miles'),('fuel',r'연료|fuel'),
                                     ('co2',r'배출|탄소|CO[₂2]|emission')] if matches(p,q))
        return review(ctx,draft,metrics,en)

    draft['values'].update({k:v for k,v in event_values.items() if k in report_plan.FORM_FIELDS.get(draft['kind'],'').split()})
    if title and not copying:
        value=q[title.end():].strip().split(',')[0]
        if (quote:=matches(r'^[“"‘](.+?)[”"’]',value)):value=quote[1]
        value=re.sub(r'\s*(?:[으]?로|[이]?라고)\s*(?:바꿔|변경|수정|고쳐|해\s*줘).*$', '', value)
        value=value.strip(' "“”‘’')
        if not value or len(value)>120 or not matches(r'바꿔|바꾸|변경|수정|고쳐|해\s*줘|부탁|[:=]',q):
            return clarify('원하는 보고서 제목을 알려 주세요.','Specify the report title.')
        draft['title']=value
    if copying:
        if requested['kind'] not in ('free',draft['kind']):
            draft.pop('title',None)
        if requested['kind']!='free':
            draft['kind']=requested['kind']
        draft['values'].update({k:v for k,v in requested['values'].items() if k not in ('start','end')})
        for key in ('fuelUsed','fuelGrade','note'):
            if key in requested:
                draft[key]=requested[key]
        docs = ctx.db.documents(ctx.user)
        new_sources = [doc for _,_,doc in req.document_matches(q,docs)]
        draft['sources']=list(dict.fromkeys([*draft.get('sources',[]),*new_sources]))
    if memo and not copying:
        text = note_text(q)
        if (matches(DROP,q) or matches(r'비워',q)) and not text:
            draft.pop('note',None)
        elif text and not matches(DROP,q):
            draft['note'] = '\n'.join(filter(None,[draft.get('note'),text])) if matches(r'추가|덧붙|뒤에\s*붙여|도\s*(?:적어|기록)|append|add',q) else text
        else:
            return clarify()
    # Parse the date clause independently so a date inside a remark stays literal.
    date_clause=re.sub(r'[“‘"].*?[”’"]', '',q) if memo else q
    if period and matches(WHEN+'|'+LAST+'|'+FIRST+'|'+RESTORE,date_clause):
        try:
            update_period(date_clause,draft)
        except Clarification as err:
            return clarify(err.ko,err.en)
        except (ValueError,OverflowError):
            return clarify()
        refresh_records(ctx,draft)
    if matches(r'HAE\s*\d|선박.{0,5}(?:변경|바꿔)|vessel',q) and (editing or copying):
        try:
            ships=req.named_ships(q,ctx.db.ships())
        except ValueError:
            ships=[]
        if len(ships)!=1:
            return clarify('등록된 선박 한 척을 지정해 주세요.','Choose one registered vessel.')
        if ships[0]['id']!=draft.get('shipId'):
            if 'baseRecordIds' in draft:
                return clarify('선택한 기록은 원래 선박에 속합니다. 새 선박의 기록을 조회한 뒤 초안을 만들어 주세요.',
                               'The selected records belong to the original vessel. Select records for the new vessel first.')
            draft['shipId']=ships[0]['id']
            draft['values'].update(ship=ships[0]['name'],imo=ships[0].get('imo') or '')
            refresh_records(ctx,draft)
    elif not (memo or period or copying or language or title or event_values):
        return clarify()
    if language:
        draft['language']=language
    return {'task':'report_draft','status':'completed','reportDraft':draft}


def normalize_dates(q):
    q=re.sub(r'(?<![\w/])(\d{1,2})/(\d{1,2})\s*[~–-]\s*(\d{1,2})/(\d{1,2})(?![\d/])',
             r'\1월 \2일부터 \3월 \4일까지',q)
    return re.sub(r'(?<![\w/])(\d{1,2})/(\d{1,2})(?![\d/])',r'\1월 \2일',q)


class Clarification(ValueError):
    def __init__(self,ko,en):
        self.ko,self.en=ko,en


def dates_for(text, values, year=None):
    ref=values.get('start') or values.get('end')
    normalized=normalize_dates(text)
    normalized=re.sub(r'\b('+report_dialogue.EN_MONTH+r')\s+(\d{1,2})\b',
                      lambda m: str(next(i for i,name in enumerate(report_dialogue.MONTHS,1)
                                         if name.lower().startswith(m[1].lower())))+'월 '+m[2]+'일',
                      normalized,flags=re.I)
    _,periods=date_slots(normalized,default_year=int(ref[:4]) if ref else year,
                         default_month=int(ref[5:7]) if ref else None)
    if len(periods)!=1 or periods[0].start>periods[0].end:
        raise ValueError('period')
    return periods[0]


def filter_sources(draft, allowed):
    keep=set(allowed)
    removed=set(draft.get('sources',[]))-keep
    draft['sources']=list(dict.fromkeys(allowed))
    if 'contextParts' in draft:
        parts=[p for p in draft['contextParts'] if not p.get('documentId') or p['documentId'] in keep]
        draft.update(contextParts=parts,contextNote='\n'.join(p['text'] for p in parts)[:5000])
    elif removed:
        draft.pop('contextNote',None)


def review(ctx,draft,metrics,en):
    rows=selected_records(ctx,draft)
    values=draft['values']
    parts=[]
    for metric in dict.fromkeys(metrics):
        if metric=='count':
            parts.append(f'{len(rows)} records' if en else f'운항 기록 {len(rows)}건')
        elif metric=='period':
            parts.append(' ~ '.join(values.get(k) or '—' for k in ('start','end')))
        else:
            key='fuel' if metric=='co2' else metric
            name,unit={'fuel':('Fuel' if en else '연료','t'),'distance':('Distance' if en else '거리','nm'),
                       'co2':('CO₂','tCO₂')}[metric]
            total=None
            if rows and all(r.get(key) is not None and (metric!='co2' or r.get('factor') is not None) for r in rows):
                total=sum(r[key]*(r['factor'] if metric=='co2' else 1) for r in rows)
            elif not rows:
                total=draft.get('fuelUsed') if metric=='fuel' else values.get('distance') if metric=='distance' else None
            amount=f'{float(total):,.4f}'.rstrip('0').rstrip('.')+' '+unit if total is not None else ('unavailable' if en else '산출 자료 없음')
            parts.append(name+' '+amount)
    return {'task':'report_review','status':'completed','reportContext':draft,'notice':' · '.join(parts)}


def set_ship(ctx,draft,mention):
    ships=req.named_ships(mention,ctx.db.ships())
    if len(ships)!=1:
        raise Clarification('등록된 선박 한 척을 지정해 주세요.','Specify one registered vessel.')
    ship=ships[0]
    if 'baseRecordIds' in draft and draft.get('shipId')!=ship['id']:
        raise Clarification('선택한 기록은 기존 선박의 기록입니다. 새 선박에서 사용할 기록을 지정해 주세요.',
                            'Select records for the new vessel.')
    draft.update(shipId=ship['id'])
    draft['values'].update(ship=ship['name'],imo=ship.get('imo') or '')


def apply_changes(ctx,draft,changes):
    values=draft['values']
    scope_changed=False
    for item in changes:
        field,op,value=item['field'],item['op'],item['text'].strip()
        if field=='period':
            if ((op=='exclude' and matches(FIRST+'|'+LAST,value)) or
                    (op=='restore' and not matches(WHEN,normalize_dates(value)))):
                update_period(normalize_dates(value)+(' 제외' if op=='exclude' else ' 복구'),draft)
                scope_changed=True
                continue
            p=dates_for(value,values)
            if op=='restore':
                if p.start!=p.end:raise ValueError('restore range')
                restore_date(draft,p.start)
            elif op=='exclude':
                if p.start!=p.end or not values.get('start') or not values['start']<=p.start<=values.get('end',''):
                    raise ValueError('date outside scope')
                days=set(draft.get('excludedDates',[]))
                days.add(p.start)
                draft['excludedDates']=sorted(days)
            elif op in ('set','only'):values.update(start=p.start,end=p.end)
            elif op=='end':values['end']=p.end
            elif op=='start':values['start']=p.start
            else:raise ValueError('date operation')
            scope_changed=True
        elif field=='ship' and op=='set':
            set_ship(ctx,draft,value)
            scope_changed=True
        elif field=='language' and op=='set':
            if matches(r'영어|영문|English',value):draft['language']='en'
            elif matches(r'한국어|한글|국문|Korean',value):draft['language']='ko'
            else:raise ValueError('language')
        elif field=='document':
            existing=draft.get('sources',[])
            docs=ctx.db.documents(ctx.user)
            mentions=req.document_matches(value,docs)
            if len({(a,b) for a,b,_ in mentions})!=len(mentions):
                raise Clarification('같은 제목에 해당하는 문서가 여럿입니다. 문서 번호나 전체 제목을 알려 주세요.',
                                    'Several documents match. Specify the reference number or full title.')
            ids=[i for _,_,i in mentions]
            if not ids and len(existing)==1 and op in ('exclude','only') and matches(r'(?:그|이|방금|이전|직전)\s*(?:자료|문서|지침|근거)|(?:that|previous) (?:source|document)',value):
                ids=list(existing)
            if op=='clear' and not ids:
                if not matches(r'모든|전체|전부|모두|all',value):
                    raise ValueError('which document')
                filter_sources(draft,[])
            elif not ids:
                raise Clarification('포함하거나 제외할 등록 문서의 제목을 알려 주세요.','Specify the registered document title.')
            elif op=='only':filter_sources(draft,ids)
            elif op in ('exclude','clear'):filter_sources(draft,[i for i in existing if i not in ids])
            elif op=='set':filter_sources(draft,[*existing,*ids])
            else:raise ValueError('document operation')
        else:
            if field not in report_plan.COMMON | set(report_plan.FORM_FIELDS[draft['kind']].split()):
                raise Clarification('선택한 양식에 해당 항목이 없습니다. 비고에 담을까요?',
                                    'This form has no matching field. Include it in remarks?')
            target=draft if field in ('note','title','fuelUsed','fuelGrade') else values
            if op=='clear':
                target.pop(field,None)
                continue
            if op=='append' and field=='note':
                target[field]='\n'.join(filter(None,[target.get(field),value]))
                continue
            if op!='set':raise ValueError('field operation')
            if field in report_events.ROLES:
                value=report_events.clock(value,values.get(field,''),values.get('unberth','') if field=='sosp' else '')
            if field in ('distance','hours','fore','aft','speed','wave','fuelUsed'):
                number=re.fullmatch(r'(\d+(?:\.\d+)?)\s*(?:nm|kn|m|h|t|미터|톤|해리|시간)?',value,re.I)
                if not number:raise ValueError('number')
                value=number[1]
            if field=='title' and len(value)>120:raise ValueError('title')
            target[field]=value
    if values.get('start') and values.get('end') and values['start']>values['end']:
        raise ValueError('period')
    if scope_changed and (values.get('start') or values.get('end') or 'recordIds' in draft):
        refresh_records(ctx,draft)


def explicit_followup(ctx,q,existing,plan):
    """Combine explicit scoping instructions with the model's other validated operations."""
    if matches(r'규정|법령|운항\s*기록\s*중|검색해|조회해',q) and not matches(REPORT,q):
        return plan
    extra,protected,metrics,preview,keep=report_dialogue.literal_changes(q,ctx)
    if preview and not extra and not (plan and plan.get('changes')):
        raise Clarification('가정 계산에 적용할 날짜 또는 기록 조건을 알려 주세요.',
                            'Specify which records to use for this hypothetical calculation.')
    if not extra and not protected:
        if metrics and matches(r'제외|빼고|exclude|without',q) and report_dialogue.DAY.search(q) and not (plan or {}).get('changes'):
            raise Clarification('계산에 포함할 기록의 날짜 범위를 확인해 주세요.',
                                'Specify which date range to include in the calculation.')
        if not plan and metrics and matches(r'아까.{0,5}하던|earlier draft|지금.{0,8}초안',q) and not matches(r'바꾸|바꿔|변경|적어|빼|추가|수정',q):
            return dict(action='review',changes=[],metrics=metrics,kind=None,reuse=False)
        return plan
    if preview and not any(op['field']=='period' for op in extra) and not (plan or {}).get('changes'):
        raise Clarification('가정 계산에서 제외할 날짜를 알려 주세요.','Which dates should the calculation exclude?')
    ops=[op for op in (plan or {}).get('changes',[]) if op['field'] not in protected]
    if plan and matches(r'(?:언어만|language only)',q):
        ops=[op for op in ops if op['field']=='language']
    single_fields={op['field'] for op in extra if op['field'] in ('ship','language','note','title')}
    ops=[op for op in ops if op['field'] not in single_fields]
    for op in extra:
        if op['field'] in protected:
            continue
        # A parsed field may contain several dates or sources; keep all explicit operands.
        if op['field']=='period' and op['op']=='restore' and report_dialogue.DAY.search(op['text']):
            parsed=dates_for(op['text'],existing['values'])
            ops=[prior_op for prior_op in ops if not (
                prior_op['field']=='period' and prior_op['op']=='restore' and report_dialogue.DAY.search(prior_op['text'])
                and dates_for(prior_op['text'],existing['values'])==parsed)]
        if op not in ops:
            ops.append(op)
    if not plan:
        plain=report_dialogue.QUOTES.sub('',q)
        if not any(op['field']=='note' for op in ops) and 'note' not in protected and matches(NOTE,q):
            memo=matches(NOTE,q)
            clause=q[memo.start():]
            value=note_text(clause)
            if value and matches(r'적어|입력|넣어|덧붙|추가|남겨|기재|비고\s*:',clause):
                ops.append(dict(field='note',op='append' if matches(r'덧붙|추가',clause) else 'set',text=value))
        # Preserve ordinary combined edits when a remark or a metric accompanies another field.
        if not any(op['field']=='period' for op in ops) and matches(WHEN+'|'+LAST+'|'+FIRST,plain) and matches(r'부터|까지|시작일|종료일|빼|제외',plain):
            trial=deepcopy(existing)
            update_period(plain,trial)
            for boundary in ('start','end'):
                if trial['values'].get(boundary)!=existing['values'].get(boundary):
                    if trial.get('trimmedDates')!=existing.get('trimmedDates'):
                        ops.append(dict(field='period',op='exclude',text=(matches(LAST+'|'+FIRST,plain))[0]))
                        break
                    ops.append(dict(field='period',op=boundary,text=trial['values'][boundary]))
        events=report_events.literal_fields(plain,existing['kind'],existing['values'])
        allowed=report_plan.FORM_FIELDS[existing['kind']].split()
        for k,v in events.items():
            if k in allowed:
                ops.append(dict(field=k,op='set',text=v))
    requested_metrics=list(dict.fromkeys([*(plan or {}).get('metrics',[]),*metrics]))
    if (keep or protected and not ops) and not preview:
        if not requested_metrics:
            return dict(action='clarify',changes=[],metrics=[],kind=None,reuse=False)
        return dict(action='review',changes=[],metrics=requested_metrics,kind=None,reuse=False)
    if not ops:
        return plan
    return dict(action='preview' if preview or (plan or {}).get('action')=='preview' else 'edit',
                changes=ops,metrics=requested_metrics,kind=None,reuse=False)


def proposal(ctx,q,prior,requested,year,settings):
    """Resolve and validate one immutable proposal. No editor save or session mutation."""
    if prior and hasattr(ctx.db,'can_read_answer') and not ctx.db.can_read_answer(ctx.user,prior):
        prior={}
    reference=report_dialogue.QUOTES.sub('',q)
    field_reference=matches(r'(?:보고서|초안|리포트)(?:의|에서|에 있는)\s*(?:비고|메모|제목|종료일|시작일|선박|언어|근거)',reference)
    if field_reference and report_dialogue.BACK.search(reference):
        requested=None
    previous=prior
    q,prior,choice=report_dialogue.target(ctx,q,prior,requested)
    if choice:
        return choice,'rules'
    original_q=q
    q=report_dialogue.event_reply(q,prior)
    existing=active(ctx,prior,q) if prior else None
    if existing and not prior.get('reportDraft') and not prior.get('reportContext'):
        prior={**prior,'reportContext':existing}
    report_words=matches(REPORT+r'|(?:입항|출항|운항|정오|항차|당직).{0,12}(?:보고|서류|양식|서식|일보|일지)|서식.{0,12}(?:작성|부탁)|handover sheet|logbook',q)
    contextual=bool(prior and matches(REUSE+r'|한\s*(?:장|부)|작성해|인계용|turn .{0,20} into|write it up',q))
    if not (requested or report_words or existing or contextual):
        return None,None
    if not existing and (prior.get('reportDraft') or prior.get('reportContext')) and not requested:
        return None,None
    if (existing and prior is not previous and matches(r'돌아가|다시\s*열어|reopen|go back',q)
            and not matches(NOTE+r'|제목|기간|거리|연료.{0,6}합계|적어|변경|바꿔|빼|추가|수정|edit|change|update',q)):
        return {'task':'report_draft','status':'completed','reportDraft':deepcopy(existing)},'rules'
    plan=None if q!=original_q and existing else report_plan.interpret(q,prior,settings)
    if existing and field_reference and (plan or {}).get('action')=='create' and plan['changes']:
        plan={**plan,'action':'edit','kind':None}
    if q!=original_q and existing:
        # A one-field reply supplies the missing event for the previous, explicit clock.
        role=next((k for k,p in report_events.ROLES.items() if matches(p,q)),None)
        if role:
            plan=dict(action='edit',changes=[dict(field=role,op='set',text=prior['pendingReportClock'])],
                      kind=None,reuse=False,metrics=[])
    action=(plan or {}).get('action')
    method='report_model' if settings and plan and q==original_q else 'rules'
    en=(req.language_request(q) or (existing or {}).get('language') or ctx.body.get('language'))=='en' or not matches('[가-힣]',q)

    def ask(ko,eng):
        return ({**({'reportContext':existing} if existing else {}),'notice':eng if en else ko},method)

    if existing and report_events.CLOCK.search(q) and not any(matches(p,q) for p in report_events.ROLES.values()) and matches(r'시간|시각|고쳐|틀렸|바꿔|correct.{0,8}time',q) and not matches(NOTE+'|제목',q):
        answer,_=ask('어떤 시각을 고칠까요? 예를 들어 “이안”처럼 항목을 알려 주세요.',
                     'Which event time should change? For example, “unberthing”.')
        clocks=list(report_events.CLOCK.finditer(q))
        if len(clocks)==1:
            answer['pendingReportClock']=clocks[0][0]
        return answer,method
    if action=='clarify':
        return ask('어느 보고서의 어떤 항목을 어떻게 처리할까요?','Which report and field should I use?')
    normalized=normalize_dates(q)
    try:
        if existing and not requested and action in (None,'edit','review','preview'):
            plan=explicit_followup(ctx,q,existing,plan)
            action=(plan or {}).get('action')
        if action=='clarify':
            return ask('어느 항목을 변경할지 알려 주세요.','Which field should change?')
        if action=='other':
            return None,None
        if action=='preview' and existing:
            temporary=deepcopy(existing)
            apply_changes(ctx,temporary,plan['changes'])
            checked=review(ctx,temporary,plan['metrics'],en)
            checked['reportContext']=existing
            checked['notice']=('Hypothetical · ' if en else '가정 계산 · ')+checked['notice']
            return checked,method
        if action in ('edit','copy','review','preview') and not existing and not (action=='copy' and prior):
            return ask('수정하거나 확인할 초안을 먼저 지정해 주세요.','Choose a draft to edit or review.')
        if action=='review':
            if not plan['metrics']:return ask('확인할 항목을 알려 주세요.','Which report value should I check?')
            return review(ctx,existing,plan['metrics'],en),method
        if not plan and existing:
            metrics=[k for k,p in {'fuel':r'연료|기름|fuel','co2':r'배출|탄소|CO[₂2]|emission','distance':r'거리|해리|distance|how far|nautical miles','count':r'몇\s*(?:건|개)|how many','period':r'기간|period'}.items() if matches(p,q)]
            if not metrics and matches(r'까지인지|기간',q) and matches(r'확인|맞',q):
                metrics=['period']
            if metrics and matches(r'얼마|몇\s*(?:톤|해리)|알려|보여|확인|어떻게\s*돼|how|what',q) and not requested and not matches(r'HAE\s*\d|검색|만들|제외|추가|규정',q) and matches(r'초안|보고서|현재|지금|이번|draft|report|합쳐서|총\s*몇|까지인지',q):
                return review(ctx,existing,metrics,en),method
        create=action=='create' or action=='copy' and not existing
        copying=action=='copy' or existing and requested and (not plan or action=='create') and (matches(REUSE,q) or report_dialogue.copy_material(q))
        if copying and existing:
            create=False
        editing=action=='edit'
        reused=plan['reuse'] if plan else bool(matches(REUSE,q))
        if not plan:
            if not requested and report_words and not (existing and not matches(r'보고서|리포트|report|일보',q)) and matches(r'한\s*(?:장|부)|(?:일보|보고서|보고)\s*초안에|묶어|뽑아|붙여|써\s*줘',q) and not matches(r'어떻게|[?？]|말고|하지\s*마|쓰지\s*마',q):
                requested=req.report_request(q+' 보고서를 작성해 줘')
            create=bool(requested and not copying)
        if create:
            draft=deepcopy(requested or {'values':{},'kind':req.report_kind(q)})
            if plan:
                draft={'kind':plan['kind'] or req.report_kind(q),'values':{}}
            draft['language']='en' if en else 'ko'
            oldscope=prior.get('reportScope') or prior.get('recordSelection',{}).get('scope',{}) if reused else {}
            if not plan and matches(WHEN,normalized):
                p=dates_for(normalized,oldscope,year)
                draft['values'].update(start=p.start,end=p.end)
            ships=req.named_ships(q,ctx.db.ships())
            if ships or matches(r'\bHAE\s*\d+',q):set_ship(ctx,draft,q)
            # A locally supplied event narrative can refer to itself ("이걸로").
            inherited=reused and (bool(prior) or not report_events.literal_fields(q,draft['kind']))
            if req.enrich_draft(ctx,draft,q,reuse=inherited) is False:
                return ask('초안에 사용할 기록이나 근거 문서를 먼저 지정해 주세요.','Specify the records or readable source to reuse.')
        elif copying or editing:
            draft=deepcopy(existing)
            if copying:
                newkind=(plan or {}).get('kind') or (requested or {}).get('kind')
                if newkind and newkind!='free' and newkind!=draft['kind']:
                    draft.update(kind=newkind)
                    draft.pop('title',None)
                    shared=report_plan.COMMON|set(report_plan.FORM_FIELDS[newkind].split())|{'ship','imo','start','end'}
                    draft['values']={k:v for k,v in draft['values'].items() if k in shared}
        elif existing and not plan:
            if matches(r'같은\s*(?:날짜|기간)|그대로',q) and matches(r'아니라|거였어|선박.{0,6}바꿔',q) and matches(r'HAE\s*\d+',q):
                draft=deepcopy(existing)
                set_ship(ctx,draft,q)
                refresh_records(ctx,draft)
                result={'reportDraft':draft}
            else:
                result=followup(ctx,normalized,prior,requested)
            if result is None:return None,None
            if 'reportDraft' not in result:return result,method
            draft=result['reportDraft']
        else:
            return None,None
        if plan:
            apply_changes(ctx,draft,plan['changes'])
            if create and draft.get('shipId') and not draft.get('recordIds') and req.ALL_RECORDS.search(q):
                refresh_records(ctx,draft)
        else:
            fields=report_events.literal_fields(q,draft['kind'],draft['values'])
            draft['values'].update({k:v for k,v in fields.items() if k in report_plan.FORM_FIELDS[draft['kind']].split()})
            if copying and requested:
                draft['values'].update({k:v for k,v in requested.get('values',{}).items() if k not in ('start','end')})
            if create and not draft.get('note') and (m:=matches(r'초안에\s*(.+?)(?:이?라고)\s*남겨',q)):
                draft['note']=m[1].strip()
            docs=ctx.db.documents(ctx.user)
            mentions=req.document_matches(q,docs)
            if mentions:
                if matches(r'만(?:으로|\s*(?:연결|포함|사용))|only',q):
                    filter_sources(draft,[i for a,b,i in mentions if not matches(r'^.{0,6}(?:제외|빼)',q[b:])])
                elif matches(DROP,q):
                    removed={i for a,b,i in mentions if matches(r'^.{0,8}(?:제외|빼|삭제)',q[b:]) or matches(r'(?:exclude|remove)\s*$',q[:a])}
                    filter_sources(draft,[i for i in draft.get('sources',[]) if i not in removed])
            if matches(r'(?:연료|MGO|VLSFO|HFO|LNG|MDO)(?:를|을)?\s*\d',q) and (m:=matches(r'(\d+(?:\.\d+)?)\s*톤\s*(?:사용|소모)',q)):
                draft['fuelUsed']=m[1]
                grade=matches(r'(?<![a-z])(MGO|VLSFO|HFO|LNG|MDO)(?![a-z])',q)
                if grade:draft['fuelGrade']=grade[1].upper()
        if draft.get('recordIds') and draft.get('fuelUsed') is not None:
            raise Clarification('연결된 기록의 연료 값과 직접 입력한 사용량 중 어느 값을 양식에 넣을까요?',
                                'Use fuel from the records or the supplied consumption?')
        if copying and existing:
            draft['parentDraftKey']=existing.get('draftKey') or prior.get('id')
        if create or copying:
            draft['draftKey']=str(uuid4())
        elif 'draftKey' not in draft:
            draft['draftKey']=prior.get('id') or str(uuid4())
        result={'task':'report_draft','status':'completed','reportDraft':draft}
        if existing and not create:
            old=existing.get('values',{})
            changed=[k for k in dict.fromkeys([*old,*draft['values']]) if old.get(k)!=draft['values'].get(k)]
            changed.extend(k for k in ('kind','title','note','language','sources','recordIds','fuelUsed','fuelGrade') if existing.get(k)!=draft.get(k))
            if existing.get('excludedDates',[])!=draft.get('excludedDates',[]):changed.append('excludedDates')
            if changed:result['changedReportFields']=changed
        if plan and plan['metrics']:
            result['reportReviewSummary']=review(ctx,draft,plan['metrics'],en)['notice']
        return result,method
    except Clarification as err:
        return ask(err.ko,err.en)
    except (ValueError,OverflowError) as err:
        if str(err) in ('clock','daypart'):
            return ask('어떤 시각을 뜻하나요? 해당 항목과 오전·오후 또는 24시간제 시각을 알려 주세요.',
                       'Specify the event and its time using AM/PM or a 24-hour clock.')
        return ask('변경할 값과 적용 범위를 확인해 주세요. 날짜는 유효한 시작일과 종료일 순서로 알려 주세요.',
                   'Check the field and scope. For a date range, give a valid start and end in order.')
