from types import SimpleNamespace
from unittest import TestCase
from uuid import uuid4

from api import question_requests as requests
from api.report_conversation import followup
from tools.report_calculations import calculation_excerpt


class ConversationReports(TestCase):
    def setUp(self):
        self.cid=str(uuid4())
        self.rows=[dict(id=str(d),date=f'2026-09-{d}',ship='s',distance=100,fuel=d,factor=3)
                   for d in range(22,29)]
        self.docs=[]
        self.last={}
        self.db=SimpleNamespace(ships=lambda:[{'id':'s','name':'HAE 01'}],
            documents=lambda user:self.docs, ship_records=lambda ship:self.rows,
            record_page=lambda *args:[{'body':r,'matches':7} for r in self.rows],
            one=lambda sql,args: {'response':self.last} if args[1]=='crew' else None)
        self.ctx=SimpleNamespace(body={'conversationId':self.cid,'context':{'previousQueryId':self.cid}},
                                 user={'id':'crew'},db=self.db)

    def listed(self):
        self.last=requests.list_records(self.ctx,'HAE 01의 2026년 9월 22~28일 운항 기록을 보여줘',lambda ctx,fields,routing:fields)
        self.last.update(id=self.cid)
        return self.draft('이걸로 항차 실적 보고서 만들어 줘')

    def draft(self,q):
        seed=requests.report_request(q)
        requests.enrich_draft(self.ctx,seed,q)
        return {'reportDraft':seed}

    def turn(self,prior,q):
        return followup(self.ctx,q,prior,requests.report_request(q))

    def test_list_revise_append_check_copy(self):
        original=self.listed()
        self.assertEqual(len(original['reportDraft']['recordIds']),7)
        for q in ('마지막 날은 빼 줘','아, 27일까지야','종료일을 2026-09-27로 바꿔줘'):
            revised=self.turn(original,q)
            self.assertEqual(revised['reportDraft']['recordIds'],[str(d) for d in range(22,28)])
        with_note=self.turn(revised,'비고에 펌프 교체 완료 추가해 줘')
        self.assertEqual(with_note['reportDraft']['note'],'펌프 교체 완료')
        checked=self.turn(with_note,'현재 총 운항 거리는 얼마야?')
        self.assertIn('600 nm',checked['notice'])
        self.assertNotIn('reportDraft',checked)
        copy=self.turn(checked,'같은 자료로 연료 검토 보고서도 하나 만들어 줘')['reportDraft']
        self.assertEqual((copy['kind'],copy['note'],len(copy['recordIds'])),('fuel','펌프 교체 완료',6))
        self.assertEqual(original['reportDraft']['kind'],'voyage')
        self.assertEqual(len(original['reportDraft']['recordIds']),7)

    def test_ranked_subset_and_group_ids_are_preserved(self):
        self.last={'id':self.cid,'recordSelection':{'scope':{'ship':'s','start':'2026-09-22','end':'2026-09-28'},
                       'rows':[{'id':'22','recordIds':['22','23']},{'id':'28'}]}}
        draft=self.draft('그걸로 항차 실적 보고서 부탁해')
        revised=self.turn(draft,'27일까지로 바꿔 줘')['reportDraft']
        self.assertEqual(revised['recordIds'],['22','23'])
        self.assertEqual(self.turn({'reportDraft':revised},'28일까지로 다시 바꿔 줘')['reportDraft']['recordIds'],['22','23','28'])

    def test_invalid_dates_and_unrelated_requests(self):
        original=self.listed()
        self.assertNotIn('reportDraft',self.turn(original,'9월 31일까지로 바꿔 줘'))
        self.assertNotIn('reportDraft',self.turn(original,'21일까지로 바꿔 줘'))
        self.assertIsNone(self.turn(original,'HAE 02의 전체 운항 거리는 얼마야?'))
        self.assertIsNone(self.turn(original,'새 입항 보고서 하나 만들어 줘'))
        self.assertIsNone(self.turn(original,'보고서 수정하지 마'))

    def test_owner_and_revoked_evidence(self):
        self.listed()
        self.ctx.user={'id':'other'}
        self.assertNotIn('recordIds',self.draft('이걸로 항차 실적 보고서 만들어줘')['reportDraft'])
        self.assertIsNone(self.turn({'reportDraft':{'sources':['private'],'values':{}}},'비고에 메모 추가해 줘'))

    def test_calculation_excerpt_and_old_answer(self):
        run=dict(name='calculate_emissions',inputs={'fuel':200,'factor':3.114},emission=622.8,id='run1',version='v1')
        self.last=dict(id=self.cid,toolRuns=[run])
        summary=self.draft('이 계산으로 연료 검토 보고서 만들어줘')['reportDraft']['contextNote']
        for term in ('200 t','622.8 tCO₂','run1','v1'):
            self.assertIn(term,summary)
        self.assertNotIn('DWT ',summary)
        self.assertIn('12 h',calculation_excerpt(dict(name='voyage_time',elapsedHours=12)))

    def test_named_day_and_title_language_edits(self):
        original=self.listed()
        revised=self.turn(original,'25일은 빼줘')
        self.assertNotIn('25',revised['reportDraft']['recordIds'])
        titled=self.turn(revised,'제목을 9월 항차 실적으로 바꿔 줘')
        self.assertEqual(titled['reportDraft']['title'],'9월 항차 실적')
        english=self.turn(titled,'영어로 바꿔 줘')
        self.assertEqual(english['reportDraft']['language'],'en')
        self.assertEqual(english['reportDraft']['values'],original['reportDraft']['values'])

    def test_workflow_and_clarification_context(self):
        self.last={'id':self.cid,'workflow':{'results':[{'kind':'operations_summary','status':'completed',
            'ship':{'id':'s'},'period':{'start':'2026-09-24','end':'2026-09-26'}}]}}
        original=self.draft('이 결과로 운항 실적 보고서 부탁해')
        self.assertEqual(original['reportDraft']['recordIds'],['24','25','26'])
        clarified=self.turn(original,'9월 31일까지로 수정해 줘')
        revised=self.turn(clarified,'25일까지로 바꿔줘')
        self.assertEqual(revised['reportDraft']['recordIds'],['24','25'])
