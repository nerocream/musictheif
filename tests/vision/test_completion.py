"""Coverage for result messages. Does not load Qt, models or credentials."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parents[2]/'app'))
from completion import completion_notes


def result(**data):
    return dict(status='complete',mode='media',**data)


class CompletionTests(unittest.TestCase):
    def test_requested_before_scene_gate(self):
        for hand,word in [('absent','未检测到'),('static','没有明显')]:
            m=result(requested=dict(vision=True),fingering=False,scene=dict(hands=hand))
            words=completion_notes(m)
            self.assertEqual(len(words),1)
            self.assertIn(word,words[0])
            self.assertIn('指法',words[0])
            m['requested']['vision']=False
            self.assertEqual(completion_notes(m,dict(vision=True)),())

    def test_existing_run_and_printed_fingers(self):
        m=result(scene=dict(hands='absent',fingers_requested=True),fingering=False,
                 scorevideo=dict(status='partial',skipped=2,fingers=65,fingers_requested=True),
                 waterfall=dict(status='not_found'))
        notes=completion_notes(m)
        self.assertEqual(len(notes),3)
        self.assertIn('65 处指法',notes[0])
        self.assertIn('实际用指',notes[0])
        self.assertNotIn('未标注',notes[0])
        self.assertIn('2 行',notes[1])
        self.assertIn('瀑布流',notes[2])
        m['scorevideo']['fingers']=0
        self.assertIn('指法数字',completion_notes(m)[0])

    def test_off(self):
        m=result(requested=dict(vision=False,sheet=False,waterfall=False,compare=False,feedback=False),
                 scene=dict(hands='off'),fingering=False,feedback=dict(status='skipped'),
                 scorevideo=dict(status='not_found'),waterfall=dict(status='not_found'))
        self.assertEqual(completion_notes(m),())
        self.assertEqual(completion_notes(result(fingering=False)),())
        self.assertEqual(completion_notes(result(scene=dict(hands='off',fingers_requested=False))),())

    def test_unpaired(self):
        for mode in ('media','midi'):
            audio=dict(status='complete',mode=mode)
            self.assertIn('未配对',completion_notes(audio,dict(vision=True))[0])
            self.assertEqual(completion_notes(audio,dict(vision=False)),())
            self.assertEqual(completion_notes(audio),())
            only=completion_notes(audio,dict(vision=False,sheet=True,waterfall=True))
            self.assertEqual(len(only),1)
            self.assertIn('五线谱、瀑布流',only[0])
            self.assertNotIn('指法',only[0])
        self.assertEqual(completion_notes(dict(status='complete',mode='musicxml'),dict(vision=True)),())

    def test_no_false_failures(self):
        self.assertEqual(completion_notes(None),())
        for status in ('running','failed','cancelled'):
            self.assertEqual(completion_notes(dict(status=status,fingering=True)),())
        m=result(vision=dict(status='ready',candidates=28,mediapipe=dict(status='ready')),
                 feedback=dict(status='unchanged'),music=dict(status='ready'),
                 comparison=dict(comparison='ready'),scorevideo=dict(status='ready',issues=6),
                 waterfall=dict(status='aligned'),requested=dict(vision=True,cloud_music=True),
                 cloud=dict(status='not_needed'))
        self.assertEqual(completion_notes(m),())
        self.assertEqual(completion_notes(result(sheet_only=True,scorevideo={'status':'ready'})),())

    def test_candidate_stages(self):
        for info,word in [(dict(status='ready',candidates=0),'可信度'),
                          (dict(status='ready',candidates=0,mapped=0),'谱面音符'),
                          (dict(status='ready',candidates=0,mediapipe=dict(status='no_hands')),'演奏者'),
                          (dict(status='review_only',candidates=8),'复核清单'),
                          (dict(status='fallback',reason='琴键定位不可靠'),'定位琴键'),
                          (dict(status='fallback',reason='音画不同步'),'对齐')]:
            self.assertIn(word,completion_notes(result(vision=info))[0])
        for hand in ('cropped','fallback','no_hands'):
            m=result(vision=dict(status='ready',candidates=19,mediapipe=dict(status=hand)))
            self.assertIn('19 处',completion_notes(m)[0])
            m['compare']=False
            self.assertEqual(completion_notes(m),())

    def test_intermittent_and_camera_cloud(self):
        m=result(scene=dict(hands='detected',hand_ranges_s=[[1,3],[18,21]]),
                 vision=dict(status='ready',candidates=7,cloud=dict(status='failed')))
        notes=completion_notes(m)
        self.assertEqual(len(notes),2)
        self.assertIn('部分片段',notes[0])
        self.assertIn('7 处',notes[0])
        self.assertIn('云端画面',notes[1])
        m['vision']['cloud']['status']='unconfigured'
        self.assertEqual(len(completion_notes(m)),1)

    def test_retry_does_not_reannounce_inherited_steps(self):
        m=result(based_on='previous',vision=dict(status='ready',candidates=3),
                 waterfall=dict(status='mismatch'),scorevideo=dict(status='partial',skipped=2))
        self.assertEqual(completion_notes(m),())
        m['vision']['status']='fallback'
        self.assertEqual(len(completion_notes(m)),1)

    def test_failed_probe_personal_data_never_reaches_messages(self):
        raw='private message http://example.invalid/?secret=demo <html>'
        m=result(scene=dict(status='fallback',reason=raw),requested=dict(vision=True,
                 sheet=True,waterfall=True,cloud_music=True,feedback=True),
                 vision=dict(status='fallback',reason=raw),cloud=dict(status='failed',reason=raw),
                 feedback=dict(status='skipped',reason=raw))
        notes=completion_notes(m)
        self.assertEqual(len(notes),4)
        for x in ('private','http','secret','html'):self.assertNotIn(x,''.join(notes))
        for x in ('指法','五线谱','瀑布流','回放','云端'):self.assertIn(x,''.join(notes))

    def test_other_limits(self):
        m=result(scene=dict(fingers_requested=False),scorevideo=dict(status='not_found'),
                 waterfall=dict(status='not_found'),feedback=dict(status='unchanged'))
        self.assertEqual(len(completion_notes(m)),1)
        for key,info,needle in [('scorevideo',dict(status='fallback',reason='MuseScore 导出失败'),'导出'),
                               ('scorevideo',dict(status='partial',skipped=0),'不稳定'),
                               ('waterfall',dict(status='mismatch'),'对齐'),
                               ('waterfall',dict(status='uncertain'),'校准'),
                               ('waterfall',dict(status='aligned',unplaced=4),'4 个'),
                               ('music',dict(status='fallback'),'调性'),
                               ('comparison',dict(comparison='ImportError'),'音符'),
                               ('feedback',dict(status='skipped',reason='装饰音'),'装饰音')]:
            self.assertIn(needle,completion_notes(result(**{key:info}))[0])
        for mode in ('visual_only','sheet_only'):
            self.assertIn('演奏音轨',completion_notes(result(**{mode:True},requested={'feedback':True}))[0])

    def test_partial_score_alignment(self):
        sheet=dict(status='ready',compared=dict(audio=dict(status='mismatch'),waterfall=dict(status='partial')))
        m=result(scorevideo=sheet)
        self.assertIn('分别保留',completion_notes(m)[0])
        m['visual_only']=True
        self.assertIn('部分小节',completion_notes(m)[0])
        m['requested']=dict(sheet=False)
        self.assertEqual(completion_notes(m),())

    def test_legacy_metadata(self):
        self.assertEqual(completion_notes(result(scene=None,vision=None,scorevideo=[],waterfall='',
                                                 requested=None,feedback=False,cloud=False)),())
        self.assertEqual(completion_notes(result(vision=dict(status='ready',candidates=5))),())
        self.assertEqual(completion_notes(result(vision=dict(status='ready',candidates=5,
                         mediapipe={'status':[]}),cloud={'status':{}},requested={'cloud_music':True})),())


if __name__=='__main__':unittest.main()
