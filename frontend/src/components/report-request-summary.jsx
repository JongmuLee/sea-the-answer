import React from 'react';
import {forms,label,makeBody,sections,suggestedRecords} from '../lib/report-forms';

const changeNames={
  kind:'보고서 양식|Report form', title:'제목|Title', note:'특이사항|Remarks', language:'양식 언어|Form language',
  excludedDates:'제외한 날짜|Excluded dates', sources:'근거 문서|Sources', recordIds:'운항 기록|Operation records', fuelUsed:'연료 사용량|Fuel consumption', fuelGrade:'유종|Fuel grade',
};

export default function ReportRequestSummary({answer,state}){
  const seed=answer.reportDraft, en=answer.language==='en', lang=en?'en':'ko';
  const kind=seed.kind, known=Object.hasOwn(forms,kind);
  const ship=state.ships.find(s=>s.id===seed.shipId);
  const rows=suggestedRecords(seed,state);
  const chooseRecord=kind==='daily' && rows.length>1;
  const body=known ? makeBody(kind,chooseRecord?[]:rows,ship,seed,lang) : null;
  const fields=body ? sections(kind).filter(s=>!s.table).flatMap(s=>s.keys).filter(k=>
    Object.hasOwn(seed.values || {},k) && body.values[k]!=='' && body.values[k]!=null) : [];
  const sources=state.docs.filter(d=>d.active && seed.sources?.includes(d.id));
  return <section className="report-request-summary">
    <h3>{known ? (en?'Draft · ':'작성할 보고서 · ')+label(forms[kind].name,lang) :
      en?'Choose a form for this request':'요청 내용을 담을 보고서 양식을 선택해 주세요.'}</h3>
    {answer.changedReportFields?.length>0 && <p>{en?'Changed fields':'변경한 항목'} · {answer.changedReportFields.map(k=>label(changeNames[k] || k,lang)).join(', ')}</p>}
    {answer.reportReviewSummary && <p>{answer.reportReviewSummary}</p>}
    {seed.title && <p>{en?'Title':'제목'} · {seed.title}</p>}
    {(fields.length>0 || seed.fuelUsed!=null && !rows.length && ['daily','arrival','departure','fuel'].includes(kind)) && <dl>
      {fields.map(k=><React.Fragment key={k}><dt>{label(k,lang)}</dt><dd>{body.values[k]}</dd></React.Fragment>)}
      {seed.fuelUsed!=null && !rows.length && ['daily','arrival','departure','fuel'].includes(kind) &&
        <><dt>{kind==='fuel' ? (en?'Applied consumption (t)':'적용 사용량 (t)') : label('used',lang)}</dt><dd>{seed.fuelUsed} t {seed.fuelGrade || ''}</dd></>}
    </dl>}
    {rows.length>0 && <p>{en?'Operation records':'연결할 운항 기록'} · {ship?.name} · {rows.length}{en?' records':'건'}{chooseRecord && (en?' · Select one day':' · 사용할 하루를 선택하세요.')}</p>}
    {seed.shipId && !rows.length && <p>{en?'No linked operation records':'연결된 운항 기록이 없습니다.'}</p>}
    {rows.length>0 && kind==='voyage' && <p>{label('distance',lang)} · {body.tables[2][0].distance} nm</p>}
    {seed.excludedDates?.length>0 && <p>{en?'Excluded dates':'제외한 날짜'} · {seed.excludedDates.join(', ')}</p>}
    {seed.contextNote && <details><summary>{en?'Included results':'초안에 담을 조회·계산 결과'}</summary><p style={{whiteSpace:'pre-wrap'}}>{seed.contextNote}</p></details>}
    {sources.length>0 && <p>{en?'Sources':'근거 문서'} · {sources.map(d=>d.title).join(', ')}</p>}
    {seed.note && <p>{en?'Remarks':'특이사항'} · {seed.note}</p>}
  </section>;
}
