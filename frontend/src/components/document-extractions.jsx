'use client';

import { useEffect, useState } from 'react';
import { uuid } from '../lib/id';
import { UiText } from './ui-language';

export const extractionPath = '/api/document-extractions';
const states = { done: '완료', partial: '완료 · 일부 누락', failed: '실패', review: '확인 필요' };
const phases = {
  queued: '추출 대기', extracting: 'Docling 추출 중', prepared: '청크 저장 대기',
  review: '이전 방식에서 접수한 작업', indexing: '검색 색인 중',
  extraction: 'PDF 추출', publication: '검색 반영',
};
const indexStates = { pending: '대기', processing: '색인 중', done: '완료', failed: '실패', cancelled: '취소' };
const choices = { new: '검색 가능', partial: '일부 내용만 검색 가능', keep: '기존 청크 유지', exclude: '검색 제외' };
const blankPage = 'BLANK_SOURCE_PAGE';
const warningLabels = {
  CHECK_UNRECOVERED_TABLE_STRUCTURE: '표 본문이 있지만 행·열 구조를 복원하지 못했습니다.',
  CHECK_TABLE_CELLS_AND_UNITS: '표의 행·열, 값과 단위의 관계를 확인하세요.',
  CHECK_FORMULA_STRUCTURE: '분모, 근호와 첨자 등 수식 구조를 확인하세요.',
  CHECK_NATIVE_READING_ORDER: '원본과 본문의 읽기 순서를 확인하세요.',
  CHECK_OCR_AGAINST_PAGE: 'OCR 내용을 원본과 대조하세요.',
  NO_SEARCHABLE_TEXT: '검색에 사용할 본문이 없습니다.',
  INVALID_SEARCH_CHUNK: '깨진 문자 또는 저장할 수 없는 청크를 제외했습니다.',
  UNMAPPED_GLYPH: '원본의 일부 문자를 확인할 수 없습니다.',
  UNPLACED_INLINE_SYMBOL: '본문 기호를 원래 문장에 연결하지 못했습니다.',
  TABLE_UNVERIFIED_CELLS: '표에서 확인 가능한 부분을 저장했습니다. 나머지 셀과 도해는 원본을 확인하세요.',
  INCOMPLETE_FORMULA: '수식 구조를 확인할 수 없습니다.',
  FORMULA_SOURCE_MISMATCH: '수식의 문자나 값이 원본과 일치하지 않습니다.',
  FORMULA_UNIT_LOSS: '수식에 포함된 단위를 확인할 수 없습니다.',
  INCOMPLETE_TABLE_FORMULA: '표 안의 수식 구조를 확인할 수 없습니다.',
  TABLE_TEXT_LOSS: '표 안의 일부 값을 확인할 수 없습니다.',
  MISSING_TABLE_HEADERS: '표 머리글을 확인할 수 없습니다.',
  UNRESOLVED_TABLE_PANELS: '표의 열과 행이 연결되는 방식을 확인할 수 없습니다.',
  SOURCE_TEXT_LOSS: '원본의 일부 본문이 추출에서 누락되었습니다.',
  CUDA_OUT_OF_MEMORY: 'GPU 메모리가 부족해 추출이 중단되었습니다.',
  CUDA_UNAVAILABLE: 'PDF 추출 작업자가 GPU를 사용할 수 없습니다.',
  CUDA_RUNTIME_DEPENDENCY_MISSING: 'GPU 수식 처리에 필요한 컴파일러를 찾을 수 없습니다.',
  VERSION_CONFLICT: '처리 중 문서 또는 원본이 변경되었습니다.',
  INDEXING_FAILED: '검색 색인 재시도 횟수를 초과했습니다.',
  HUMAN_TRANSCRIPTION: '관리자가 원본을 보고 교정했습니다.',
};
const reasonText = code => warningLabels[code.split(':')[0]] || code;

function jobStatus(job) {
  return states[job.state] || '처리 중';
}

function JobStatus({ job }) {
  return <span className="pdf-job-status" data-state={job.state}><UiText>{jobStatus(job)}</UiText></span>;
}

function useExtractionJobs(api, onPublished) {
  const [jobs, setJobs] = useState([]);
  const [error, setError] = useState('');
  useEffect(() => {
    let stopped = false;
    let timer;
    async function refresh() {
      try {
        const data = await api.request(extractionPath);
        if (!stopped) {
          setJobs(data.jobs);
          setError('');
          await onPublished(data.jobs);
        }
      } catch (e) {
        if (!stopped && e.code !== 'BUSY') setError(e.message);
      } finally {
        if (!stopped) timer = setTimeout(refresh, 3500);
      }
    }
    refresh();
    return () => { stopped = true; clearTimeout(timer); };
  }, [api, onPublished]);
  return { jobs, error };
}

export function DocumentExtraction({ api, logicalId, onPublished }) {
  const { jobs } = useExtractionJobs(api, onPublished);
  const job = jobs.find(entry => entry.logicalId === logicalId);
  return job && <button type="button" className="btn" data-action="reviewExtraction" data-id={job.id}>
    <UiText>PDF 등록상세</UiText>
  </button>;
}

export function PendingPdfDocuments({ api, onPublished, documents, query, kind, status, icon, emptyState, children }) {
  const { jobs, error } = useExtractionJobs(api, onPublished);
  const registered = new Set(documents.map(document => document.logical_id));
  const pending = status === 'old' ? [] : jobs.filter(job => !job.baseRevision && !job.publishedId &&
    !registered.has(job.logicalId) && (kind === 'all' || kind === job.kind) &&
    (job.title + ' ' + (job.reference || '')).toLowerCase().includes(query));
  return <>
    {error && <p role="alert" className="inline-error">{error}</p>}
    {pending.map(job => <div className="docrow" key={job.id}>
      <div className="docicon">{icon}</div>
      <div className="docmain">
        <h3>{job.title}</h3>
        <JobStatus job={job} />
      </div>
      <button type="button" className="btn sm" data-action="reviewExtraction" data-id={job.id}>
        <UiText>열기</UiText>
      </button>
    </div>)}
    {children || (!pending.length && emptyState)}
  </>;
}

export function ReprocessBatch({ documents, api }) {
  const [selected, setSelected] = useState(() => new Set());
  const [statuses, setStatuses] = useState({});
  const [busy, setBusy] = useState(false);
  const eligible = documents.filter(doc => doc.hasPdf && doc.currentRevision);
  const available = eligible.filter(doc => !statuses[doc.id]?.submitted);
  const selection = available.filter(doc => selected.has(doc.id));
  const allSelected = selection.length > 0 && selection.length === available.length;

  function selectDocument(id, checked) {
    setSelected(current => {
      const next = new Set(current);
      if (checked) next.add(id);
      else next.delete(id);
      return next;
    });
  }

  async function submit() {
    if (busy || selection.length === 0) return;
    setBusy(true);
    try {
      for (const doc of selection) {
        const id = statuses[doc.id]?.id || 'extract-' + uuid();
        try {
          await api.request(extractionPath, { id, revision: doc.id });
          setStatuses(current => ({ ...current, [doc.id]: { id, submitted: true } }));
        } catch (error) {
          setStatuses(current => ({ ...current, [doc.id]: { id, error: error.message } }));
        }
      }
    } finally { setBusy(false); }
  }
  return <div>
    {eligible.length === 0 ? <p><UiText>현재 문서 목록 조건에 맞는 재등록 대상이 없습니다.</UiText></p> : <>
      <p className="small muted"><UiText>현재 문서 목록 조건에 맞는 PDF를 재등록합니다.</UiText></p>
      <div className="status-line">
        <label><input type="checkbox" checked={allSelected} disabled={busy || available.length === 0}
          ref={input => { if (input) input.indeterminate = selection.length > 0 && !allSelected; }}
          onChange={event => setSelected(event.target.checked ? new Set(available.map(doc => doc.id)) : new Set())} />{' '}
          <UiText>전체 선택</UiText></label>
        <button type="button" className="btn sm" disabled={busy || selection.length === 0}
          onClick={() => setSelected(new Set())}><UiText>선택 해제</UiText></button>
        <span role="status"><UiText>선택</UiText> {selection.length} / {available.length}</span>
      </div>
    </>}
    {eligible.map(doc => <div className="status-line" key={doc.id}>
      <label><input type="checkbox" checked={selected.has(doc.id)} disabled={busy || statuses[doc.id]?.submitted}
        onChange={event => selectDocument(doc.id, event.target.checked)} /> {doc.title}</label>
      {statuses[doc.id]?.error && <span role="alert">{statuses[doc.id].error}</span>}
      {statuses[doc.id]?.submitted && <span role="status"><UiText>재등록 접수 완료</UiText></span>}
    </div>)}
    <button type="button" className="btn primary mt" onClick={submit}
      disabled={busy || selection.length === 0}>
      <UiText>선택 문서 재등록</UiText>
    </button>
  </div>;
}

function chunkLines(text) {
  const lines = text.split('\n');
  const parts = [];
  for (const line of lines) {
    const row = line.startsWith('|') && line.endsWith('|');
    if (!parts.length || parts.at(-1).table !== row) parts.push({ table: row, lines: [] });
    parts.at(-1).lines.push(line);
  }
  return parts;
}

function cells(line) {
  return line.slice(1, -1).split(/(?<!\\)\|/).map(cell => cell.trim().replaceAll('\\|', '|'));
}

function ChunkPreview({ chunks }) {
  return chunks.map((chunk, index) => <section key={index} className="mt">
    <h4>{chunk.heading}</h4>
    {chunkLines(chunk.text).map((part, key) => {
      if (!part.table) return <p key={key} style={{ whiteSpace: 'pre-wrap' }}>{part.lines.join('\n')}</p>;
      const rows = part.lines.map(cells);
      const hasHeader = rows[1]?.every(cell => /^:?-+:?$/.test(cell));
      return <div key={key} style={{ overflowX: 'auto' }}>
        <table>
          {hasHeader && <thead><tr>{rows[0].map((cell, column) => <th key={column} scope="col">
            {cell.replaceAll('<br>', ' / ')}
          </th>)}</tr></thead>}
          <tbody>{rows.slice(hasHeader ? 2 : 0).map((row, rowIndex) => <tr key={rowIndex}>
            {row.map((cell, column) => <td key={column}>{cell.replaceAll('<br>', ' / ')}</td>)}
          </tr>)}</tbody>
        </table>
      </div>;
    })}
  </section>);
}

const examples = {
  text: [{ kind: 'text', heading: '', text: '' }],
  table: [{ kind: 'table', heading: '', headers: ['항목', '값 (단위)'], rows: [['', '']] }],
  formula: [{ kind: 'formula', heading: '', latex: '' }],
};

export function ExtractionReview({ id, api, onPublished }) {
  const [job, setJob] = useState(null);
  const [page, setPage] = useState(1);
  const [detail, setDetail] = useState(null);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [editor, setEditor] = useState(null);
  const [showPdf, setShowPdf] = useState(false);
  const path = extractionPath + '/' + encodeURIComponent(id);
  const state = job?.state;
  const version = job?.version;
  const count = job?.pageCount;
  useEffect(() => {
    let stopped = false;
    let timer;
    async function load() {
      try {
        const data = await api.request(path);
        if (!stopped) {
          setJob(data.job);
          await onPublished([data.job]);
        }
      } catch (e) { if (!stopped && e.code !== 'BUSY') setError(e.message); }
      if (!stopped) timer = setTimeout(load, 3000);
    }
    load();
    return () => { stopped = true; clearTimeout(timer); };
  }, [api, path, onPublished]);
  useEffect(() => {
    let stopped = false;
    if (count) api.request(path + '/page/' + page).then(data => {
      if (!stopped) setDetail(data);
    }).catch(e => { if (!stopped) setError(e.message); });
    return () => { stopped = true; };
  }, [api, path, page, count, version]);
  const current = detail?.page === page ? detail : null;
  if (!job) return <p role={error ? 'alert' : 'status'}>{error || '추출 작업을 불러오는 중입니다.'}</p>;

  const omissions = Object.entries(job.omissions || {});
  const canCorrect = ['review', 'applied'].includes(job.extractionState) ||
    job.extractionState === 'failed' && job.error === 'NO_SEARCHABLE_TEXT';
  const canRetry = job.extractionState === 'failed' ||
    job.extractionState === 'review' && !job.publishedId && (!job.baseRevision || job.uploaded);
  const label = number => {
    const issue = job.issues[number];
    return number + '쪽' + (job.omissions?.[number] ? ' · 누락' : issue?.errors.length ? ' · 오류' :
      issue?.review.some(code => code !== blankPage) ? ' · 확인' : '');
  };
  const isBlank = current?.review.includes(blankPage) && !current.errors.length && !current.chunks.length;
  function selectPage(number) {
    setPage(number);
    setEditor(null);
  }
  async function act(action, values) {
    setBusy(true);
    setError('');
    try {
      const data = await api.request(extractionPath + '/' + action, { id, version, ...values });
      setJob(data.job);
      setEditor(null);
    } catch (e) { setError(e.message); }
    finally { setBusy(false); }
  }
  function saveCorrection() {
    try { return act('correct', { page, blocks: JSON.parse(editor) }); }
    catch { setError('본문·표·수식 교정 형식을 확인해 주세요.'); }
  }
  return <div>
    <h3>{job.title}</h3>
    <p role="status"><UiText>{jobStatus(job)}</UiText>
      {(job.failurePhase || phases[state]) && ' · ' + phases[job.failurePhase || state]}
      {job.error && ' · ' + reasonText(job.error)}</p>
    <a className="btn sm" href={path + '/pdf#page=' + page} target="_blank" rel="noreferrer">원본 PDF {page}쪽 열기</a>
    {Object.keys(job.indexes).length > 0 && <dl className="pdf-job-indexes">
      {Object.entries({ opensearch: 'OpenSearch', chroma: 'Chroma' }).map(([engine, name]) =>
        <div key={engine}><dt>{name}</dt><dd>{indexStates[job.indexes[engine]?.state] || '대기'} {job.indexes[engine]?.error_code}</dd></div>)}
    </dl>}
    {canRetry && <button type="button" className="btn mt" disabled={busy}
      onClick={() => act('retry', {})}><UiText>{job.failurePhase === 'indexing' ? '색인 재시도' : 'PDF 추출 재시도'}</UiText></button>}
    {!!omissions.length && <details className="mt">
      <summary><UiText>누락된 물리 페이지</UiText> {omissions.length}쪽</summary>
      <ul className="pdf-job-omissions">{omissions.map(([number, reasons]) => <li key={number}>
        <button type="button" className="btn sm" onClick={() => selectPage(Number(number))}>{number}쪽</button>
        <span>{choices[job.decisions[number]]} · {reasons.map(reasonText).join(' · ')}</span>
      </li>)}</ul>
    </details>}
    {!!count && <>
      <div className="actions mt">
        <label>물리 페이지 <select value={page} onChange={event => selectPage(Number(event.target.value))}>
          {Array.from({ length: count }, (_, index) => <option key={index + 1} value={index + 1}>{label(index + 1)}</option>)}
        </select></label>
        <button type="button" className="btn sm" onClick={() => setShowPdf(!showPdf)}>
          {showPdf ? '원본 닫기' : '원본 미리보기'}
        </button>
        {isBlank && <span className="small muted"><UiText>원본 빈 페이지</UiText></span>}
        {choices[job.decisions[page]] && <span>현재 적용 · {choices[job.decisions[page]]}</span>}
      </div>
      {showPdf && <iframe className="pdf-frame mt" title={'원본 PDF ' + page + '쪽'}
        key={page} src={path + '/pdf#page=' + page} />}
      {current && <>
        {current.review.filter(code => code !== blankPage)
          .map(code => <p key={code} className="small muted">{warningLabels[code] || code}</p>)}
        {current.errors.map(code => <p key={code} className="inline-error">{reasonText(code)}</p>)}
        {!isBlank && <details key={'chunks-' + page}>
          <summary>추출 결과</summary>
          <ChunkPreview chunks={current.chunks} />
        </details>}
        {current.previous.length > 0 && <details key={'previous-' + page}>
          <summary>현재 개정의 검색 청크</summary><ChunkPreview chunks={current.previous} />
        </details>}
        {canCorrect && !isBlank && <div className="actions mt">
          <button type="button" className="btn sm" disabled={busy} onClick={() => act('retry', { page })}>이 쪽 재추출</button>
          <button type="button" className="btn sm" disabled={busy} onClick={() => act('retry', { page, ocr: true })}>이 쪽 OCR 재시도</button>
          <button type="button" className="btn sm" disabled={busy} onClick={() => setEditor(editor === null ? '[]' : null)}>이 쪽 교정</button>
        </div>}
        {editor !== null && <div className="mt">
          <div className="actions">
            {Object.entries({ text: '본문 예시', table: '표 예시', formula: '수식 예시' }).map(([kind, title]) =>
              <button type="button" className="btn sm" key={kind}
                onClick={() => {
                  try {
                    setEditor(JSON.stringify([...JSON.parse(editor), ...examples[kind]], null, 2));
                  } catch { setError('교정 입력 형식을 먼저 확인해 주세요.'); }
                }}>{title} 추가</button>)}
          </div>
          <label className="field mt">원본과 대조한 이 페이지 전체의 교정 내용
            <textarea value={editor} rows={8} onChange={event => setEditor(event.target.value)} />
          </label>
          <button type="button" className="btn" disabled={busy} onClick={saveCorrection}>교정 저장</button>
        </div>}
      </>}
    </>}
    {error && <p role="alert" className="inline-error mt">{error}</p>}
  </div>;
}
