import React, {useEffect, useState} from 'react';
import {UiText} from './ui-language';

export const documentRoles = [['admin', '관리자'], ['operator', '운영자'], ['viewer', '일반 사용자']];
export const documentScopes = [
  ['all', '로그인 사용자'],
  ['operator', '운영자·관리자'],
  ['admin', '관리자 전용'],
];

const rolesByScope = {
  all: ['admin', 'operator', 'viewer'],
  operator: ['admin', 'operator'],
  admin: ['admin'],
};

export function DocumentAccess({document, loadImpact}) {
  const previous = document?.meta?.scope ?? 'all';
  const [scope, setScope] = useState(previous);
  const [impact, setImpact] = useState(null);
  const changed = Boolean(document && scope !== previous);

  useEffect(() => {
    if (!changed) return;
    let current = true;
    loadImpact(document.id).then(
      result => { if (current) setImpact(result.answerCounts); },
      () => { if (current) setImpact(false); },
    );
    return () => { current = false; };
  }, [changed, document?.id, loadImpact]);

  const losesAccess = documentRoles.filter(([role]) =>
    rolesByScope[previous].includes(role) && !rolesByScope[scope].includes(role));
  const gainsAccess = documentRoles.filter(([role]) =>
    !rolesByScope[previous].includes(role) && rolesByScope[scope].includes(role));

  return <div className="field">
    <label htmlFor="f-scope"><UiText>열람 범위</UiText></label>
    <select id="f-scope" name="scope" value={scope} onChange={event => setScope(event.target.value)}>
      {documentScopes.map(([value, label]) =>
        <option key={value} value={value}><UiText>{label}</UiText></option>)}
    </select>
    {changed && <div className="notice mt" role="status">
      <strong><UiText>권한 변경 영향</UiText></strong>
      {losesAccess.map(([role, label]) => <div key={role}>
        <UiText>{label}</UiText>{' · '}<UiText>열람 및 채팅 근거에서 제외</UiText>
        {impact && <>{' · '}{impact[role] || 0}{' '}<UiText>건의 저장 답변에서 이 문서 참조</UiText></>}
      </div>)}
      {gainsAccess.map(([role, label]) => <div key={role}>
        <UiText>{label}</UiText>{' · '}<UiText>열람 가능</UiText>
        {impact && <>{' · '}{impact[role] || 0}{' '}<UiText>건의 저장 답변에서 이 문서 참조</UiText></>}
      </div>)}
      <div className="small muted">
        <UiText>저장하면 이 문서를 참조한 기존 답변에도 새 권한이 적용됩니다.</UiText>
        {impact === null && <div><UiText>저장 답변 참조 건수를 확인하는 중입니다.</UiText></div>}
        {impact === false && <div><UiText>저장 답변 참조 건수를 불러오지 못했습니다.</UiText></div>}
      </div>
    </div>}
  </div>;
}
