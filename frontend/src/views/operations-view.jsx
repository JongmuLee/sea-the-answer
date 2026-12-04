import {UiText} from '../components/ui-language';
import {UiControl} from '../components/ui-language';
import React from 'react';
import SkillsPanel from '../components/skills-panel';
import PortReferencePanel from '../components/port-reference-panel';
import * as helpers from '../components/common';
export function createOperationsViews(model, views) {
  const noop = () => {};
  const { state, currentShip, records, metrics, canWrite, isAdmin } = model;
  const { btn, badge, n, options, head, empty, stat } = helpers;
  const seriesColor = (index) => ['#167d83', '#667a9a', '#ae7230'][index] || `hsl(${(index * 137.5) % 360} 50% 40%)`;
  const metricLabels = {
    fuel: ['연료 소비량', 't'],
    emission: ['CO₂ 배출량', 't CO₂'],
    distance: ['운항거리', 'nm'],
    speed: ['속력', 'kn'],
    intensity: ['단순 탄소집약도', 'gCO₂/(DWT·nm)'],
  };
  function valueOf(r, key, ship) {
    return key === 'emission'
      ? r.fuel * r.factor
      : key === 'intensity'
        ? r.distance > 0 && ship?.dwt > 0
          ? (r.fuel * r.factor * 1e6) / (ship.dwt * r.distance)
          : null
        : r[key];
  }
  function chartSVG(
    ids = [state.ship],
    metric = state.metric,
    source = state.operationRecords,
    vessels = state.ships,
    from = state.from,
    to = state.to,
  ) {
    const lists = ids.map((id) =>
        source.filter((r) => r.ship === id && r.date >= from && r.date <= to)
          .sort((a, b) => a.date.localeCompare(b.date)),
      ),
      dates = [...new Set(lists.flat().map((r) => r.date))].sort();
    if (!dates.length)
      return empty('이 기간의 기록이 없어요', '선박과 조회 기간을 확인해 주세요.');
    const values = lists
        .flatMap((rs, i) =>
          rs.map((r) =>
            valueOf(
              r,
              metric,
              vessels.find((s) => s.id === ids[i]),
            ),
          ),
        )
        .filter((v) => v !== null);
    if (!values.length) return empty('표시할 지표 값이 없습니다.', '기록의 운항거리와 선박의 DWT를 확인하세요.');
    const max = Math.max(1, ...values) * 1.1,
      W = 900,
      H = 220,
      left = 70,
      right = 30,
      top = 15,
      bottom = 35,
      x = (i) => left + (i * (W - left - right)) / Math.max(1, dates.length - 1),
      y = (v) => H - bottom - (v / max) * (H - top - bottom);
    return (
      <UiControl as="svg"
        className={'chart'}
        viewBox={'0 0 ' + W + ' ' + H}
        role={'img'}
        aria-label={metricLabels[metric][0] + ' 추이. 상세 값은 아래 표에서 확인할 수 있습니다.'}
      >
        {[0, 0.25, 0.5, 0.75, 1].map((t, __index) => (
          <React.Fragment key={__index}>
            {
              <>
                <line
                  x1={left}
                  y1={y(t * max)}
                  x2={W - right}
                  y2={y(t * max)}
                  stroke={'#e7eef1'}
                ></line>
                <text
                  x={'60'}
                  y={y(t * max) + 4}
                  textAnchor={'end'}
                  fontSize={'11'}
                  fill={'#7a8c98'}
                >
                  {n(t * max, max > 100 ? 0 : 1)}
                </text>
              </>
            }
          </React.Fragment>
        ))}
        {dates
          .filter((_, i) => i % Math.max(1, Math.ceil(dates.length / 8)) === 0)
          .map((d, __index) => (
            <React.Fragment key={__index}>
              {
                <text
                  x={x(dates.indexOf(d))}
                  y={H - 7}
                  textAnchor={'middle'}
                  fill={'#7a8c98'}
                  fontSize={'11'}
                >
                  {d.slice(5)}
                </text>
              }
            </React.Fragment>
          ))}
        {lists.map((list, ix) => {
          const color = seriesColor(ix),
            ship = vessels.find((s) => s.id === ids[ix]),
            valid = list.filter((r) => valueOf(r, metric, ship) !== null);
          return (
            <React.Fragment key={ix}>
              {
                <>
                  <polyline
                    fill={'none'}
                    stroke={color}
                    strokeWidth={'2.7'}
                    points={valid
                      .map((r) => [x(dates.indexOf(r.date)), y(valueOf(r, metric, ship))].join(','))
                      .join(' ')}
                  ></polyline>
                  {valid.map((r, __index) => (
                    <React.Fragment key={__index}>
                      {
                        <circle
                          cx={x(dates.indexOf(r.date))}
                          cy={y(valueOf(r, metric, ship))}
                          r={'3'}
                          fill={color}
                        >
                          <title>{`${ship?.name || ids[ix]} · ${r.date}: ${n(valueOf(r, metric, ship), 3)} ${metricLabels[metric][1]}`}</title>
                        </circle>
                      }
                    </React.Fragment>
                  ))}
                </>
              }
            </React.Fragment>
          );
        })}
      </UiControl>
    );
  }
  function metricValue(record, metric) {
    const value = valueOf(record, metric, state.ships.find(ship => ship.id === record.ship));
    return value == null ? '—' : n(value, metric === 'intensity' ? 3 : 1);
  }
  function operationTable(rows, editable = false, showShip = false, metric = null) {
    const ordered = [...rows].sort((a, b) => b.date.localeCompare(a.date));
    return (
      <div className="tablewrap"><table>
        <thead><tr>
          {['날짜', ...(showShip ? ['선박'] : []), ...(metric ? [] : ['연료 (t)', 'CO₂ (t)', '거리 (nm)', '속력 (kn)', '확인']),
            ...(editable ? ['관리'] : [])].map(label => <th key={label} scope="col"><UiText>{label}</UiText></th>)}
          {metric && <th scope="col"><UiText>{metricLabels[metric][0]}</UiText> ({metricLabels[metric][1]})</th>}
        </tr></thead>
        <tbody>{ordered.map(r => <tr key={r.id}>
          <td>{r.date}</td>
          {showShip && <td>{state.ships.find(s => s.id === r.ship)?.name || r.ship}</td>}
          {metric ? <td>{metricValue(r, metric)}</td> : <>
          <td>{n(r.fuel)}</td><td>{n(r.fuel * r.factor)}</td><td>{n(r.distance)}</td><td>{n(r.speed)}</td>
          <td>{badge(r.sample ? '가상 예시' : r.note ? '점검 기록' : '등록 기록', r.sample ? 'warn' : '')}
            <button type="button" className="tabletitle" data-action="recordDetail" data-id={r.id}><UiText>상세</UiText></button>
          </td>
          </>}
          {editable && <td><div className="actions">
            {btn('수정', 'editRecord', 'sm', '', {'data-id': r.id})}
            {btn('삭제', 'deleteRecord', 'danger-outline sm', '', {'data-id': r.id})}
          </div></td>}
        </tr>)}</tbody>
      </table></div>
    );
  }
  function contextControls() {
    return (
      <div className="controls op-controls">
        <div className="field">
          <label htmlFor="ship"><UiText>대상 선박</UiText></label>
          <select id="ship" data-field="ship" value={state.ship} onChange={noop}>
            {options(state.ships.map(s => [s.id, <>{s.name}{s.sample && <UiText> · 예시</UiText>}</>]))}
          </select>
        </div>
        {['from', 'to'].map((id, i) => <div className="field" key={id}>
          <label htmlFor={id}><UiText>{i === 0 ? '시작일' : '종료일'}</UiText></label>
          <input id={id} type="date" data-field={id} value={state[id]} onChange={noop} />
        </div>)}
        {btn('전체 기록', 'allOperationDates', 'sm', '', {
          disabled: !state.operationRecords.some(r => r.ship === state.ship || (state.tab === 'analysis' && state.compare.includes(r.ship)))
        })}
      </div>
    );
  }
  function overview() {
    const rows = records(), m = metrics(), s = currentShip();
    const last = state.operationRecords.reduce((latest, r) =>
      r.ship === s.id && (!latest || r.date > latest.date) ? r : latest, null);
    return <>
      {contextControls()}
      <div className="op-ship-meta small muted">
        {s.sample && badge('가상 예시', 'warn')}
        {s.type && <span>{s.type}</span>}
        {s.dwt > 0 && <span>DWT {n(s.dwt, 0)} t</span>}
        {last && <span><UiText>최근 기록</UiText> {last.date}
          {last.position && <> · {last.position}</>}
          {last.speed != null && <> · {n(last.speed)} kn</>}
        </span>}
        {isAdmin() && btn('선박 정보', 'editShip', 'ghost sm', '', {'data-id': s.id})}
      </div>
      {rows.length > 0 && <>
        <h3 className="op-section-label"><UiText>선택 기간 합계</UiText></h3>
        <div className="grid4 op-stats">
          {stat('운항거리', n(m.distance), 'nm', '', 'ship')}
          {stat('연료 소비량', n(m.fuel), 't', '')}
          {stat('CO₂ 배출량', n(m.co2), 't CO₂', '')}
          {stat('점검 기록', m.anomalies, '건', '', 'alert')}
        </div>
      </>}
      <div className="sectiontitle mt op-record-heading">
        <h3><UiText>운항 기록</UiText> {rows.length}<UiText>건</UiText></h3>
        <div className="actions wrap">
          {btn('CSV 내보내기', 'exportRecords', 'ghost sm', 'download', {disabled: !rows.length})}
          {isAdmin() && btn('기록 등록', 'newRecord', 'primary sm', 'plus')}
        </div>
      </div>
      <div className="card">{rows.length ? operationTable(rows, isAdmin()) :
        empty('이 기간의 기록이 없어요', last ? '전체 기록을 눌러 다른 날짜의 기록을 확인하세요.' :
          '선택한 선박에 등록된 운항 기록이 없습니다.')}</div>
    </>;
  }
  function analysisChart(ids) {
    return (
      <div className={'card pad'}>
        <div className={'sectiontitle'}>
          <h3>
            <UiText>{metricLabels[state.metric][0]}</UiText>
            <UiText>{' 추이'}</UiText>
          </h3>
          <UiControl as="select"
            className={'control'}
            aria-label={'표시 지표'}
            data-field={'metric'}
            value={state.metric}
            onChange={noop}
          >
            {options(Object.entries(metricLabels).map(([k, v]) => [k, v[0]]))}
          </UiControl>
        </div>
        {chartSVG(ids)}
        <p className={'small muted'}>
          <UiText>{'단위: '}</UiText>
          {metricLabels[state.metric][1]}
          {state.metric === 'intensity' && <UiText>{' · CII 등급을 의미하지 않습니다.'}</UiText>}
        </p>
      </div>
    );
  }
  function analysis() {
    const ids = [state.ship, ...state.compare.filter(id => id !== state.ship)];
    const rows = ids.flatMap(id => records(id));
    return <>
      {contextControls()}
      {state.ships.length > 1 && <details className="op-compare mb">
        <summary><UiText>비교 선박 추가</UiText>{ids.length > 1 && ` (+${ids.length - 1})`}</summary>
        <div className="compare-controls">{state.ships.filter(s => s.id !== state.ship).map(s =>
          <label className="checkline" key={s.id}><input type="checkbox" data-compare={s.id}
            checked={ids.includes(s.id)} onChange={noop} />{s.name}</label>)}</div>
      </details>}
      {analysisChart(ids)}
      <div className="legend mt">{ids.map((id, i) => <span key={id} style={{'--legend-color': seriesColor(i)}}>
        {state.ships.find(s => s.id === id)?.name}
      </span>)}</div>
      {rows.length > 0 && <details className="card pad mt op-values">
        <summary><UiText>날짜별 수치 보기</UiText></summary>
        {operationTable(rows, false, ids.length > 1, state.metric)}
      </details>}
      <PortReferencePanel />
      <SkillsPanel key={state.ship} group="operations" />
    </>;
  }
  function calculation() {
    const c = state.calc,
      v = state.calcInputs;
    return (
      <div className={'grid2'}>
        <form id={'calcForm'} className={'card pad'}>
          <div className={'sectiontitle'}>
            <h3><UiText>{'계산 입력값'}</UiText></h3>
            {badge('서버 계산', 'teal')}
          </div>
          {state.ships.length > 0 && <details className="op-import mb">
            <summary><UiText>운항 기록에서 값 가져오기</UiText></summary>
            {contextControls()}
            {btn('선택 기록에서 가져오기', 'useSampleInputs', 'sm', 'database', {disabled: !records().length})}
            {!records().length && <p className="small muted"><UiText>이 기간의 기록이 없어요</UiText></p>}
          </details>}
          {state.calcSource && <p className="small muted mb" role="status"><UiText>입력값 출처</UiText>
            {' · '}{state.calcSource.ship} · {state.calcSource.from} ~ {state.calcSource.to}</p>}
          <div className={'grid2 mb'}>
            {[
              ['fuel', '연료 소비량 (t)', 0, 1e7],
              ['factor', '배출계수 (t CO₂/t)', 0.000001, 10],
              ['dwt', '재화중량 (DWT, t)', 0.000001, 1e7],
              ['distance', '운항거리 (nm)', 0.000001, 1e7],
            ].map(([id, l, min, max], __index) => (
              <React.Fragment key={__index}>
                {
                  <div className={'field'}>
                    <label htmlFor={id}><UiText>{l}</UiText></label>
                    <input
                      id={id}
                      name={id}
                      data-calc={id}
                      type={'number'}
                      min={min}
                      max={max}
                      step={'any'}
                      value={v[id]}
                      required
                      onChange={noop}
                    />
                  </div>
                }
              </React.Fragment>
            ))}
          </div>
          <div className={'inline-error mb'} role={'alert'}>
            {state.calcError}
          </div>
          <button
            className={'btn primary'}
            {...(state.calcBusy
              ? {
                  disabled: true,
                }
              : {})}
          >
            <UiText>{state.calcBusy ? '계산 중…' : '지표 계산'}</UiText>
          </button>
        </form>
        <div>
          <div className={'calculation-result'} aria-live={'polite'}>
            <h3><UiText>{'계산 결과'}</UiText></h3>
            {c ? (
              <>
                <div className={'mt'}><UiText>{'CO₂ 배출량'}</UiText></div>
                <div className={'stat-value'}>
                  {n(c.emission, 3)} <small>{'t CO₂'}</small>
                </div>
                <div className={'divider'}></div>
                <div><UiText>{'단순 탄소집약도'}</UiText></div>
                <div className={'stat-value'}>
                  {n(c.intensity, 3)} <small>{'gCO₂/(DWT·nm)'}</small>
                </div>
                <p className="small"><UiText>선택 기간의 참고값입니다. 공식 CII 등급(A~E)은 제공하지 않습니다.</UiText></p>
                <p className={'formula'}>
                  {c.formula}
                  <br />
                  <UiText>{'계산 버전: '}</UiText>
                  {c.version}
                </p>
              </>
            ) : (
              <p className={'mt'}><UiText>{'입력값을 확인하고 계산을 실행하세요.'}</UiText></p>
            )}
          </div>
          <UiText>{c && canWrite() ? btn('계산 결과를 보고서에 담기', 'calcReport', 'mt', 'edit') : ''}</UiText>
        </div>
      </div>
    );
  }
  function timeTool() {
    const t = state.timeInputs,
      r = state.timeResult;
    return (
      <details className={'card pad time-tool'}>
        <summary><UiText>{'항해 시각 계산'}</UiText></summary>
        <form id={'timeForm'}>
          <div className={'grid2'}>
            {[
              ['start', '시작 UTC', 'datetime-local'],
              ['end', '종료 UTC', 'datetime-local'],
              ['before', '시작 오프셋 (분)', 'number'],
              ['after', '종료 오프셋 (분)', 'number'],
            ].map(([id, l, type], __index) => (
              <React.Fragment key={__index}>
                {
                  <div className={'field'}>
                    <label htmlFor={'time-' + id}><UiText>{l}</UiText></label>
                    <input
                      id={'time-' + id}
                      data-time={id}
                      type={type}
                      value={t[id]}
                      required
                      onChange={noop}
                    />
                  </div>
                }
              </React.Fragment>
            ))}
          </div>
          <p className={'inline-error'} role={'alert'}>
            {state.timeError}
          </p>
          <button
            className={'btn'}
            {...(state.timeBusy
              ? {
                  disabled: true,
                }
              : {})}
          >
            <UiText>{'시간 계산'}</UiText>
          </button>
        </form>
        {r ? (
          <p className={'mt'}>
            <UiText>{'실제 경과 '}</UiText>
            {n(r.elapsedHours)}
            <UiText>{'시간 · 선내 시계 차이 '}</UiText>
            {n(r.clockHours)}
            <UiText>{'시간'}</UiText>
          </p>
        ) : (
          ''
        )}
      </details>
    );
  }
  function operationsPage() {
    const overviewTab = state.tab === 'overview';
    return <section className="op-page">
      {head('운항 정보', '기록을 관리하고, 변화를 비교하고, 지표를 계산하세요.',
        (overviewTab || (!state.ships.length && state.tab === 'analysis')) && isAdmin() && <>
          {btn('선박 등록', 'newShip', 'sm', 'ship')}
          {btn('CSV 불러오기', 'importOperations', 'sm', 'database')}
        </>)}
      <div className="tabs">
        {[['overview', '운항 기록'], ['analysis', '분석'], ['calculation', '지표 계산']].map(([id, label]) =>
          <button key={id} type="button" className={'tab ' + (state.tab === id ? 'active' : '')}
            data-tab={id} aria-pressed={state.tab === id}><UiText>{label}</UiText></button>)}
      </div>
      {state.tab === 'calculation' ? <>{calculation()}{timeTool()}</> :
        !state.ships.length ? empty('등록된 선박이 없습니다.',
          isAdmin() ? '선박을 등록하거나 예시 기록을 확인하세요.' : '관리자에게 선박 등록을 요청해 주세요.',
          isAdmin() && btn('가상 예시로 둘러보기', 'seedExample', 'sm')) :
        overviewTab ? overview() : analysis()}
    </section>;
  }
  return {
    metricLabels,
    valueOf,
    chartSVG,
    operationTable,
    contextControls,
    operationsPage,
  };
}
