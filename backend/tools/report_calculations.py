"""A traceable text excerpt for inserting a completed calculation into a draft."""
def calculation_excerpt(run):
    groups = {
        'calculate_emissions': (
            [('fuel','Fuel','t'),('factor','Factor','tCO₂/t'),('dwt','DWT','t'),('distance','Distance','nm')],
            [('emission','CO₂','tCO₂'),('intensity','Intensity','gCO₂/(DWT·nm)')]),
        'voyage_time': (
            [('start','Start','UTC'),('end','End','UTC'),('before','Start offset','min'),('after','End offset','min')],
            [('elapsedHours','Elapsed','h'),('clockHours','Ship clock','h')]),
    }
    spec=groups.get(run.get('name'))
    if not spec:
        return ''
    lines=[]
    for data,fields in ((run.get('inputs') or {},spec[0]),(run,spec[1])):
        terms=[f'{label} {data[key]} {unit}' for key,label,unit in fields if data.get(key) is not None]
        if terms:
            lines.append(' · '.join(terms))
    if lines:
        if run.get('name')=='calculate_emissions':
            lines.append('공식 CII 등급 미산정 / No official CII rating')
        lines.append(' · '.join(str(v) for v in (run.get('name'),run.get('version'),run.get('id')) if v))
    return '\n'.join(lines)
