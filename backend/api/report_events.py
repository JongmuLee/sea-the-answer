"""Normalize report event times. Only explicit values may populate a form."""
import re

HOURS = ('영','한','두','세','네','다섯','여섯','일곱','여덟','아홉','열','열한','열두')
DIGITS = '영일이삼사오육칠팔구'
DAYPART = r'오전|오후|새벽|아침|저녁|밤|낮'
CLOCK = re.compile(r'(?:(?P<part>'+DAYPART+r')\s*)?(?:(?P<h>[0-9]{1,2}):(?P<m>[0-9]{2})(?!\d)|'
                   r'(?P<spoken>\d{1,2}|열\s*한|열\s*두|'+'|'.join(HOURS[1:])+r')\s*시(?:\s*(?:(?P<half>반)|(?P<mins>\d{1,2}|[일이삼사오육칠팔구십]{1,3})\s*분))?)'
                   r'(?:\s*(?P<ap>[ap]m)\b)?', re.I)
ROLES = {'alongside':r'접안|올\s*패스트|all fast|줄\s*(?:다\s*)?잡',
         'unberth':r'이안|줄\s*(?:풀|놓)|부두를?\s*떠|let go|unberth',
         'eta':r'(?<![a-z])ETA(?![a-z])|도착\s*예정|예정\s*도착|도착(?:은|이)|estimated arrival',
         'sosp':r'(?<![a-z])SOSP(?![a-z])|항해(?:를)?\s*시작|start of sea passage',
         'eosp':r'(?<![a-z])EOSP(?![a-z])|항해(?:를)?\s*(?:종료|마쳤)|end of sea passage'}


def minute(s):
    if not s:
        return 0
    if s.isdecimal():
        return int(s)
    if '십' in s:
        tens,ones=s.split('십',1)
        return (DIGITS.index(tens) if tens else 1)*10+(DIGITS.index(ones) if ones else 0)
    return DIGITS.index(s)


def clock(text, previous='', reference=''):
    m=CLOCK.search(text)
    if not m or CLOCK.search(text,m.end()):
        raise ValueError('clock')
    h=(m['h'] or m['spoken']).replace(' ','')
    h=int(h) if h.isdecimal() else HOURS.index(h)
    mins=30 if m['half'] else minute(m['m'] or m['mins'])
    part=(m['part'] or m['ap'] or '').lower()
    if mins>59 or h>23 or part and not 1<=h<=12:
        raise ValueError('clock')
    if part:
        h=h%12+(12 if part in ('오후','저녁','밤','낮','pm') else 0)
    elif m['spoken'] and 0<h<=12:
        hint=re.search(r'(\d\d):\d\d',previous or reference)
        if not hint:
            raise ValueError('daypart')
        h=h%12+(12 if int(hint[1])>=12 else 0)
    prefix=re.search(r'(\d{4}-\d\d-\d\d)[ T]$',text[:m.start()])
    if prefix:
        from datetime import date
        date.fromisoformat(prefix[1])
    saved_date=re.match(r'(\d{4}-\d\d-\d\d)[ T]',previous)
    day=prefix[1] if prefix else saved_date[1] if saved_date else ''
    return (day+' ' if day else '')+f'{h:02d}:{mins:02d}'


def literal_fields(q, kind, previous=None):
    previous=previous or {}
    out={}
    for clause in re.split(r'\s+and\s+(?=leave|keep)|[,;。]|(?<!\d)\.(?!\d)|었고|했고|났고|았고|였고|이었고',q):
        clocks=list(CLOCK.finditer(clause))
        roles=[(m.start(),key) for key,p in ROLES.items() for m in re.finditer(p,clause,re.I)]
        if len(set(key for _,key in roles))==1 and clocks:
            key=roles[0][1]
            if len(clocks)>1 and not re.search(r'아니라|아니고|말고|instead',clause,re.I):
                raise ValueError('clock')
            m=clocks[-1]
            prefix=re.search(r'\d{4}-\d\d-\d\d[ T]$',clause[:m.start()])
            value=clause[prefix.start() if prefix else m.start():m.end()]
            out[key]=clock(value,previous.get(key,''),out.get('unberth','') if key=='sosp' else '')
    for key,p in {'next':r'(?:다음\s*(?:기항지|항구)?|차항)(?:만|를|는|은|은요)?\s*[:=]?\s*([가-힣A-Za-z]{2,24}?)(?=항(?:으로|이야|이고|[,.\s]|$)|으로|이야|이고|[, .]|$)',
                  'berth':r'(?:선석|berth)(?:을|은|만|도)?\s*[:=]?\s*(?:넣자\.\s*)?([A-Z]\s*[-–]\s*\d+)',
                  'fore':r'(?:선수\s*흘수|앞흘수)\s*[:=]?\s*(\d+(?:\.\d+)?)\s*(?:m|미터)',
                  'aft':r'(?:선미\s*흘수|뒤흘수)\s*[:=]?\s*(\d+(?:\.\d+)?)\s*(?:m|미터)'}.items():
        m=re.search(p,q,re.I)
        if m:
            out[key]=m[1]+('항' if key=='next' and q[m.end():].startswith('항') else '')
    if kind in ('arrival','departure') and (m:=re.search(r'(?:^|\s)([가-힣]{2,10}?)(?:항)?에서\s*(?=아침|저녁|오전|오후|\d|출항|접안)',q)):
        out['port']=q[m.start(1):q.index('에서',m.start(1))]
    return out
