'use client';

import { useEffect, useState } from 'react';
import { uuid } from '../lib/id';
import { UiText } from './ui-language';

export const extractionPath = '/api/document-extractions';
const states = {
  queued: '추출 대기', extracting: '추출 중', review: '검토 필요',
  indexing: '색인 중', done: '완료', failed: '실패',
};
const choices = { new: '새 청크 적용', keep: '기존 청크 유지', exclude: '검색 제외' };
const warningLabels = {
  CHECK_UNRECOVERED_TABLE_STRUCTURE: '표 본문이 있지만 행·열 구조를 복원하지 못했습니다.',
  CHECK_TABLE_CELLS_AND_UNITS: '표의 행·열, 값과 단위의 관계를 확인하세요.',
  CHECK_FORMULA_STRUCTURE: '분모, 근호와 첨자 등 수식 구조를 확인하세요.',
  CHECK_NATIVE_READING_ORDER: '원본과 본문의 읽기 순서를 확인하세요.',
  CHECK_OCR_AGAINST_PAGE: 'OCR 내용을 원본과 대조하세요.',
  NO_SEARCHABLE_TEXT: '검색에 사용할 본문이 없습니다.',
  HUMAN_TRANSCRIPTION: '관리자가 원본을 보고 교정했습니다.',
};

export function ExtractionJobs({ api, logicalId }) {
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
        }
      } catch (e) {
        if (!stopped && e.code !== 'BUSY') setError(e.message);
      } finally {
        if (!stopped) timer = setTimeout(refresh, 3500);
      }
    }
    refresh();
    return () => { stopped = true; clearTimeout(timer); };
  }, [api]);
  const visible = logicalId ? jobs.filter(job => job.logicalId === logicalId).slice(0, 1) : jobs;
  if (error) return <p role="alert" className="inline-error">{error}</p>;
  if (!visible.length) return null;
  return <section className="card pad mt" aria-label="PDF 추출 작업">
    <h3><UiText>PDF 추출 작업</UiText></h3>
    {visible.map(job => <div className="status-line" key={job.id}>
      <span>{job.title}</span>
      <div className="actions">
        <span role="status"><UiText>{states[job.state]}</UiText></span>
        <button type="button" className="btn sm" data-action="reviewExtraction" data-id={job.id}>
          <UiText>작업 상세</UiText>
        </button>
      </div>
    </div>)}
  </section>;
}

export function ReprocessBatch({ documents, api, onOpen }) {
  const [selected, setSelected] = useState({});
  const [statuses, setStatuses] = useState({});
  const [busy, setBusy] = useState(false);
  const eligible = documents.filter(doc => doc.hasPdf && doc.currentRevision);
  async function submit() {
    setBusy(true);
    try {
      for (const doc of eligible.filter(doc => selected[doc.id] && !statuses[doc.id]?.job)) {
        const id = statuses[doc.id]?.id || 'extract-' + uuid();
        try {
          const { job } = await api.request(extractionPath, { id, revision: doc.id });
          setStatuses(current => ({ ...current, [doc.id]: { id, job } }));
        } catch (error) {
          setStatuses(current => ({ ...current, [doc.id]: { id, error: error.message } }));
        }
      }
    } finally { setBusy(false); }
  }
  return <div>
    {eligible.length === 0 && <p><UiText>원본 PDF가 있는 현재 개정이 없습니다.</UiText></p>}
    {eligible.map(doc => <div className="status-line" key={doc.id}>
      <label><input type="checkbox" checked={!!selected[doc.id]} disabled={busy || !!statuses[doc.id]?.job}
        onChange={event => setSelected({ ...selected, [doc.id]: event.target.checked })} /> {doc.title}</label>
      {statuses[doc.id]?.error && <span role="alert">{statuses[doc.id].error}</span>}
      {statuses[doc.id]?.job && <button type="button" className="btn sm"
        onClick={() => onOpen(statuses[doc.id].job.id)}><UiText>접수 완료 · 작업 상세</UiText></button>}
    </div>)}
    <button type="button" className="btn primary mt" onClick={submit}
      disabled={busy || !eligible.some(doc => selected[doc.id] && !statuses[doc.id]?.job)}>
      <UiText>선택 문서 추출 접수</UiText>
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

export function ExtractionReview({ id, api, onApplied }) {
  const [job, setJob] = useState(null);
  const [page, setPage] = useState(1);
  const [detail, setDetail] = useState(null);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [mode, setMode] = useState('');
  const [choicesByPage, setChoices] = useState({});
  const [confirmed, setConfirmed] = useState(false);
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
        if (!stopped) setJob(data.job);
      } catch (e) { if (!stopped && e.code !== 'BUSY') setError(e.message); }
      if (!stopped) timer = setTimeout(load, 3000);
    }
    load();
    return () => { stopped = true; clearTimeout(timer); };
  }, [api, path]);
  useEffect(() => {
    let stopped = false;
    if (count) api.request(path + '/page/' + page).then(data => {
      if (!stopped) setDetail(data);
    }).catch(e => { if (!stopped) setError(e.message); });
    return () => { stopped = true; };
  }, [api, path, page, count, version]);
  const current = detail?.page === page ? detail : null;
  if (!job) return <p role={error ? 'alert' : 'status'}>{error || '추출 작업을 불러오는 중입니다.'}</p>;

  const targets = job.changedPages ?? Array.from({ length: count }, (_, i) => i + 1);
  const reviewable = state === 'review';
  const affected = targets.includes(page);
  const blocking = Object.entries(job.issues).filter(([, issue]) =>
    issue.errors.length || issue.review.includes('CHECK_UNRECOVERED_TABLE_STRUCTURE'));
  const empty = number => job.issues[number]?.review.includes('NO_SEARCHABLE_TEXT');
  const initialChoice = number => empty(number) || blocking.some(([key]) => Number(key) === number) ? 'exclude' : 'new';
  const decisionFor = number => choicesByPage[number] || initialChoice(number);
  const selectedMode = mode || (blocking.length ? 'partial' : 'full');
  const counts = targets.reduce((total, number) => {
    const action = selectedMode === 'full' ? (empty(number) ? 'exclude' : 'new') : decisionFor(number);
    total[action] = (total[action] ?? 0) + 1;
    return total;
  }, {});
  const applied = Object.entries(choices).map(([value, label]) =>
    label + ' ' + Object.values(job.decisions).filter(choice => choice === value).length + '쪽').join(' · ');
  const label = number => {
    const issue = job.issues[number];
    return number + '쪽' + (issue?.errors.length ? ' · 오류' : issue?.review.length ? ' · 검토' : '');
  };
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
      setChoices({});
      setConfirmed(false);
      setEditor(null);
      if (action === 'approve') await onApplied();
    } catch (e) { setError(e.message); }
    finally { setBusy(false); }
  }
  function saveCorrection() {
    try { return act('correct', { page, blocks: JSON.parse(editor) }); }
    catch { setError('본문·표·수식 교정 형식을 확인해 주세요.'); }
  }
  return <div>
    <h3>{job.title}</h3>
    <p role="status"><UiText>{states[state]}</UiText>{job.error && ' · ' + job.error}</p>
    <a className="btn sm" href={path + '/pdf#page=' + page} target="_blank" rel="noreferrer">원본 PDF {page}쪽 열기</a>
    {job.publishedId && <p className="small">반영 결과 {applied}</p>}
    {Object.keys(job.indexes).length > 0 && <dl>
      <dt>OpenSearch</dt><dd>{job.indexes.opensearch?.state ?? '대기'} {job.indexes.opensearch?.error_code}</dd>
      <dt>Chroma</dt><dd>{job.indexes.chroma?.state ?? '대기'} {job.indexes.chroma?.error_code}</dd>
    </dl>}
    {job.extractionState === 'failed' && <button type="button" className="btn mt" disabled={busy}
      onClick={() => act('retry', count ? { page } : {})}><UiText>PDF 추출 재시도</UiText></button>}
    {!!count && <>
      <div className="actions mt">
        <label>물리 페이지 <select value={page} onChange={event => selectPage(Number(event.target.value))}>
          {Array.from({ length: count }, (_, index) => <option key={index + 1} value={index + 1}>{label(index + 1)}</option>)}
        </select></label>
        <button type="button" className="btn sm" onClick={() => setShowPdf(!showPdf)}>
          {showPdf ? '원본 닫기' : '원본 미리보기'}
        </button>
        {job.decisions[page] && <span>현재 적용 · {choices[job.decisions[page]]}</span>}
      </div>
      {showPdf && <iframe className="pdf-frame mt" title={'원본 PDF ' + page + '쪽'}
        key={page} src={path + '/pdf#page=' + page} />}
      {current && <>
        {current.review.map(code => <p key={code} className="small muted">{warningLabels[code] || code}</p>)}
        {current.errors.map(code => <p key={code} className="inline-error">{code}</p>)}
        <details open key={'chunks-' + page}>
          <summary>새 추출 청크</summary>
          <ChunkPreview chunks={current.chunks} />
        </details>
        {current.previous.length > 0 && <details key={'previous-' + page}>
          <summary>기존 검색 청크</summary><ChunkPreview chunks={current.previous} />
        </details>}
        {(reviewable || job.extractionState === 'applied') && <div className="actions mt">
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
      {reviewable && <fieldset className="mt" disabled={busy}>
        <legend>검색 적용</legend>
        <label>적용 방식 <select value={selectedMode} onChange={event => {
          setMode(event.target.value); setConfirmed(false);
        }}>
          <option value="full">전체 적용</option>
          <option value="partial">부분 적용</option>
        </select></label>
        {affected && selectedMode === 'partial' && <label className="field mt">{page}쪽 처리
          <select value={decisionFor(page)} onChange={event => {
            setChoices({ ...choicesByPage, [page]: event.target.value });
            setConfirmed(false);
          }}>
            <option value="new" disabled={!current || current.blocked}>새 청크 적용</option>
            <option value="keep" disabled={!current?.canKeep}>기존 청크 유지</option>
            <option value="exclude">검색 제외</option>
          </select>
        </label>}
        <p>{Object.entries(choices).map(([key, label]) => label + ' ' + (counts[key] ?? 0) + '쪽').join(' · ')}</p>
        {!!blocking.length && <p>차단 표시 {blocking.map(([number]) => number).join(', ')}쪽</p>}
        <label className="checkline"><input type="checkbox" checked={confirmed}
          onChange={event => setConfirmed(event.target.checked)} /> 선택한 페이지와 원본을 검토했습니다.</label>
        <button type="button" className="btn primary mt"
          disabled={!confirmed || (selectedMode === 'full' && blocking.length > 0)}
          onClick={() => act('approve', { mode: selectedMode, ...(selectedMode === 'partial' && {
            decisions: Object.fromEntries(targets.map(number => [number, decisionFor(number)])),
          }) })}>승인하고 색인</button>
      </fieldset>}
    </>}
    {error && <p role="alert" className="inline-error mt">{error}</p>}
  </div>;
}
