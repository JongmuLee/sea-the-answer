import json
from copy import deepcopy
from types import SimpleNamespace as NS
from unittest import TestCase
from unittest.mock import patch

import httpx

from api import question_requests, report_conversation, report_plan
from api.config import LLMSettings


def plan(action,changes=(),kind=None,reuse=False,metrics=()):
    return dict(action=action,kind=kind,reuse=reuse,changes=[dict(field=f,op=o,text=v) for f,o,v in changes],metrics=list(metrics))


class ReportIntentTests(TestCase):
    def setUp(self):
        self.settings=LLMSettings('https://example.invalid','test','')
        self.docs=[{'id':'a','title':'기관 점검 지침'},{'id':'b','title':'당직 인계 절차'}]
        self.db=NS(documents=lambda user:self.docs,ships=lambda:[{'id':'s','name':'HAE 01'}],
                   ship_records=lambda ship:[{'id':'r1','date':'2026-09-21','fuel':4,'factor':3,'distance':30},
                                             {'id':'r2','date':'2026-09-22','fuel':5,'factor':3,'distance':40}])
        self.ctx=NS(db=self.db,user={'id':'crew'},body={'language':'ko'})

    def ask(self,q,answer=None,model=None):
        previous=answer or {}
        settings=self.settings if model is not None else None
        response=httpx.Response(200,json={'choices':[{'finish_reason':'stop','message':{'content':json.dumps(model)}}]},
                                request=httpx.Request('POST','https://example.invalid'))
        with patch.object(report_plan.httpx,'post',return_value=response) as post:
            result,method=report_conversation.proposal(self.ctx,q,previous,question_requests.report_request(q),None,settings)
        if model is not None:self.assertEqual(post.call_count,1)
        return result

    def test_model_creates_edits_and_reviews_with_registered_data(self):
        first=self.ask('HAE 01의 9월 21일부터 22일까지 항차 실적 보고서 부탁해',model=plan('create',[
            ('ship','set','HAE 01'),('period','set','9월 21일부터 22일까지')],'voyage'))
        self.assertEqual(first['reportDraft']['recordIds'],['r1','r2'])
        second=self.ask('21일은 빼고 비고엔 정비 대기 넣어 줘. 연료 합계도 확인해.',first,plan('edit',[
            ('period','exclude','21일'),('note','set','정비 대기')],metrics=['fuel']))
        self.assertEqual(second['reportDraft']['note'],'정비 대기')
        self.assertEqual(second['reportDraft']['recordIds'],['r2'])
        self.assertIn('5 t',second['reportReviewSummary'])
        check=self.ask('지금 몇 해리에 연료 얼마지?',second,plan('review',metrics=['distance','fuel']))
        self.assertNotIn('reportDraft',check)
        self.assertIn('40 nm',check['notice'])
        final=self.ask('아까 뺀 21일 기록도 살려',check,plan('edit',[('period','restore','21일')]))
        self.assertEqual(final['reportDraft']['recordIds'],['r1','r2'])
        self.assertEqual(first['reportDraft']['recordIds'],['r1','r2'])

    def test_spoken_times_and_single_event_correction(self):
        first=self.ask('부산에서 아침 여섯 시 십오 분에 줄 풀었고, 일곱 시부터 항해 시작했어. 다음은 울산이고 저녁 여섯 시 도착 예정이야. 출항 보고 한 장 써 줘.')
        fields=first['reportDraft']['values']
        self.assertEqual({k:fields[k] for k in ['port','unberth','sosp','eta','next']},
                         dict(port='부산',unberth='06:15',sosp='07:00',eta='18:00',next='울산'))
        revised=self.ask('울산 도착은 여섯 시 반이야.',first,plan('edit',[('eta','set','여섯 시 반')]))
        self.assertEqual(revised['reportDraft']['values'],{**fields,'eta':'18:30'})
        ambiguous=self.ask('아까 시간이 틀렸어. 여섯 시 반이야.',first,plan('edit',[('unberth','set','여섯 시 반')]))
        self.assertNotIn('reportDraft',ambiguous)
        self.assertEqual(ambiguous['reportContext'],first['reportDraft'])

    def test_document_restriction_removes_provenance_and_handles_old_seeds(self):
        base={'kind':'daily','values':{},'sources':['a','b'],'contextNote':'A\nB',
              'contextParts':[{'text':'A','documentId':'a'},{'text':'B','documentId':'b'}]}
        revised=self.ask('당직 인계 절차만 남겨 줘',{'reportDraft':base},plan('edit',[('document','only','당직 인계 절차')]))
        self.assertEqual(revised['reportDraft']['contextNote'],'B')
        self.assertEqual(revised['reportDraft']['sources'],['b'])
        old=deepcopy(base)
        del old['contextParts']
        cleaned=self.ask('기관 점검 지침은 제외해.',{'reportDraft':old},plan('edit',[('document','exclude','기관 점검 지침')]))
        self.assertNotIn('contextNote',cleaned['reportDraft'])

    def test_invalid_model_value_or_field_does_not_partially_edit(self):
        before={'kind':'arrival','values':{'alongside':'04:10'}}
        for field,value in [('eta','05:40'),('alongside','07:30'),('alongside','99:91')]:
            result=self.ask('제목을 인계본으로, 시각은 05:40 또는 99:91로 바꿔 줘',{'reportDraft':before},
                            plan('edit',[('title','set','인계본'),(field,'set',value)]))
            self.assertNotIn('reportDraft',result)
            self.assertEqual(result['reportContext'],before)

    def test_model_cannot_choose_unavailable_source(self):
        result=self.ask('사내 비공개 지침만으로 일일 보고서 작성해 줘',model=plan('create',[
            ('document','only','사내 비공개 지침')],'daily'))
        self.assertNotIn('reportDraft',result)

    def test_request_for_independent_help_preserves_draft(self):
        base={'kind':'arrival','values':{'port':'울산항'}}
        self.assertIsNone(self.ask('연료 황 함유량 기준을 설명해 줘',{'reportDraft':base},plan('other')))
        self.assertEqual(base,{'kind':'arrival','values':{'port':'울산항'}})


    def test_restore_trimmed_edge_without_adding_other_vessels_or_records(self):
        previous={'reportDraft':{'kind':'voyage','shipId':'s','values':{'start':'2026-09-21','end':'2026-09-22'},
                                 'baseRecordIds':['r1','r2'],'recordIds':['r1','r2']}}
        trimmed=self.ask('마지막 날 빼 줘',previous,plan('edit',[('period','exclude','마지막 날')]))
        self.assertEqual(trimmed['reportDraft']['values']['end'],'2026-09-21')
        restored=self.ask('그 날을 복구해 줘',trimmed,plan('edit',[('period','restore','그 날')]))
        self.assertEqual(restored['reportDraft']['recordIds'],['r1','r2'])
        self.assertEqual(restored['reportDraft']['values']['end'],'2026-09-22')

    def test_time_only_update_keeps_event_date(self):
        before={'kind':'arrival','values':{'alongside':'2026-09-20 07:10'}}
        edited=self.ask('줄 다 잡은 게 07:35였어.',{'reportDraft':before},plan('edit',[('alongside','set','07:35')]))
        self.assertEqual(edited['reportDraft']['values']['alongside'],'2026-09-20 07:35')

    def test_partial_review_uses_revised_records_and_preview_keeps_original(self):
        first=self.ask('HAE 01의 2026년 9월 21일부터 22일까지 항차 실적 보고서 부탁해')
        for q,preview in [('21일은 빼고 현재 초안 거리와 연료 합계도 알려 줘.',False),
                          ('21일 없이 계산하면 거리와 연료가 얼마야? 초안은 그대로 둬.',True)]:
            result=self.ask(q,first,plan('review',metrics=['fuel']))
            msg=result.get('reportReviewSummary') or result['notice']
            self.assertIn('40 nm',msg)
            self.assertIn('5 t',msg)
            self.assertEqual(first['reportDraft']['recordIds'],['r1','r2'])
            if preview:
                self.assertNotIn('reportDraft',result)
                self.assertEqual(result['reportContext'],first['reportDraft'])
            else:
                self.assertEqual(result['reportDraft']['recordIds'],['r2'])

    def test_keep_remarks_is_not_model_supplied_content(self):
        first={'reportDraft':{'kind':'voyage','note':'급유 완료','values':{}}}
        result=self.ask('비고는 유지하고 보고서 언어만 영문으로 변경해 줘.',first,
                        plan('edit',[('note','set','유지하고'),('language','set','영문으로')]))
        self.assertEqual(result['reportDraft']['language'],'en')
        self.assertEqual(result['reportDraft']['note'],'급유 완료')

    def test_pending_clock_is_consumed_only_by_a_role_reply(self):
        first={'reportDraft':{'kind':'departure','values':{'unberth':'06:15','sosp':'07:00'}}}
        pending=self.ask('시간이 틀렸어. 06:35야.',first)
        self.assertEqual(pending['pendingReportClock'],'06:35')
        revised=self.ask('이안 말이야.',pending)
        self.assertEqual(revised['reportDraft']['values'],{'unberth':'06:35','sosp':'07:00'})
        fresh=self.ask('새 입항 보고서 하나 만들어 줘.',pending)
        self.assertNotIn('pendingReportClock',fresh)
        self.assertEqual(fresh['reportDraft']['values'],{})

    def test_target_number_remains_bound_to_the_offered_draft(self):
        self.ctx.body.update(conversationId='conversation',context={'previousQueryId':'anchor'})
        self.db.can_read_answer=lambda _,answer:answer.get('visible',True)
        old={'id':'first','reportDraft':{'kind':'voyage','draftKey':'a','values':{},'note':'원본'}}
        new={'id':'second','reportDraft':{'kind':'voyage','draftKey':'b','values':{},'note':'두 번째'}}
        self.db.all=lambda *_:[{'response':old},{'response':new}]
        pick=self.ask('아까 만든 항차 실적 초안의 비고에 “점검 완료”라고 적어 줘.',new)
        self.assertNotIn('reportDraft',pick)
        self.assertEqual(pick['pendingReportChoice']['choices'],['a','b'])
        old['visible']=False
        rejected=self.ask('1번',pick)
        self.assertNotIn('reportDraft',rejected)
        chosen=self.ask('2번',pick)['reportDraft']
        self.assertEqual((chosen['draftKey'],chosen['note']),('b','점검 완료'))
        self.assertEqual(new['reportDraft']['note'],'두 번째')

    def test_copy_from_an_answer_with_no_report_yet(self):
        self.ctx.body.update(conversationId='c',context={'previousQueryId':'b9e0cef1-3987-4650-8e34-fc7c9c42fa77'})
        prior={'conversationId':'c','id':self.ctx.body['context']['previousQueryId'],
               'reportScope':{'ship':'s','start':'2026-09-21','end':'2026-09-22','wholePeriod':True}}
        self.db.one=lambda *_:{'response':prior}
        result=self.ask('같은 자료로 연료 검토 보고서도 하나 만들어 줘.',prior,
                        plan('copy',kind='fuel',reuse=True))
        self.assertEqual(result['reportDraft']['recordIds'],['r1','r2'])

    def test_original_reference_uses_the_copy_parent(self):
        self.ctx.body.update(conversationId='c',context={'previousQueryId':'anchor'})
        self.db.can_read_answer=lambda *_:True
        unrelated={'id':'first','reportDraft':{'kind':'daily','draftKey':'x','values':{}}}
        source={'id':'source','reportDraft':{'kind':'voyage','draftKey':'v','values':{},'note':'원래 비고'}}
        copy=self.ask('같은 자료로 연료 검토 보고서 하나 만들어 줘.',source)
        self.assertEqual(copy['reportDraft']['parentDraftKey'],'v')
        self.db.all=lambda *_:[{'response':a} for a in (unrelated,source,copy)]
        revised=self.ask('원본 보고서의 비고를 “기관 확인”으로 바꿔 줘.',copy)
        self.assertEqual(revised['reportDraft']['kind'],'voyage')
        self.assertEqual(revised['reportDraft']['draftKey'],'v')
        self.assertEqual(copy['reportDraft']['note'],'원래 비고')
