from django.test import SimpleTestCase

from . import engine as e


class EngineTests(SimpleTestCase):
    """Risk_Reyestri_RCSA_v25 işçi reyestrinin düsturları ilə eyni nəticələr."""

    def test_levels(self):
        self.assertEqual([e.level_for(s) for s in (125, 64, 63, 36, 35, 15, 14, 5, 4, 1)],
                         ['critical', 'critical', 'high', 'high', 'medium', 'medium', 'low', 'low', 'very_low', 'very_low'])

    def test_scale_validation(self):
        self.assertTrue(e.is_valid_scale(3))
        for bad in (3.0, True, 0, 6, -1, '3', None):
            self.assertFalse(e.is_valid_scale(bad), bad)

    def test_effectiveness_rules(self):
        eff = lambda d, o, ev=1, date='2026-01-01', ok=True, m='inspection': e.control_effectiveness(d, o, ev, date, ok, m)
        self.assertEqual(eff('not_assessed', 'effective'), e.EFF_NOT_ASSESSED)
        self.assertEqual(eff('adequate', 'not_assessed'), e.EFF_NOT_ASSESSED)
        self.assertEqual(eff('inadequate', 'effective'), e.EFF_INEFFECTIVE)
        self.assertEqual(eff('adequate', 'ineffective'), e.EFF_INEFFECTIVE)
        self.assertEqual(eff('adequate', 'not_tested'), e.EFF_NOT_TESTED)
        self.assertEqual(eff('adequate', 'effective', ev=0), e.EFF_NOT_TESTED)
        self.assertEqual(eff('adequate', 'effective', date=None), e.EFF_NOT_TESTED)
        self.assertEqual(eff('adequate', 'effective', ok=False), e.EFF_NOT_TESTED)
        self.assertEqual(eff('adequate', 'effective', m='none'), e.EFF_NOT_TESTED)
        self.assertEqual(eff('adequate', 'effective'), e.EFF_EFFECTIVE)
        self.assertEqual(eff('adequate', 'partially_effective'), e.EFF_PARTIAL)
        self.assertEqual(eff('partially_adequate', 'effective'), e.EFF_PARTIAL)

    def test_credits(self):
        self.assertEqual([e.credit_for(x) for x in (e.EFF_EFFECTIVE, e.EFF_PARTIAL, e.EFF_INEFFECTIVE, e.EFF_NOT_TESTED, e.EFF_NOT_ASSESSED)], [2, 1, 0, 0, 0])

    def test_double_dipping_and_floor(self):
        self.assertEqual(e.residual_for_control(4, 4, 'preventive', 2)[:2], (2, 4))
        self.assertEqual(e.residual_for_control(4, 4, 'detective', 2)[:2], (4, 2))
        self.assertEqual(e.residual_for_control(4, 4, 'corrective', 2)[:2], (4, 2))
        self.assertEqual(e.residual_for_control(1, 2, 'preventive', 2)[:2], (1, 2))
        self.assertEqual(e.residual_for_control(2, 1, 'corrective', 2)[:2], (2, 1))
        self.assertEqual(e.residual_for_control(4, 4, 'combined', 2)[:2], (3, 3))
        self.assertEqual(e.residual_for_control(4, 4, 'combined', 1)[:2], (4, 3))     # INT(1/2)=0, ROUNDUP(1/2)=1
        self.assertEqual(e.residual_for_control(1, 1, 'combined', 2)[:2], (1, 1))

    def test_worst_case_per_dimension(self):
        r = e.residual_risk
        E, N = e.EFF_EFFECTIVE, e.EFF_INEFFECTIVE
        # UAT-04: MFA effektiv, PAM effektiv deyil, PoLP qismən -> ən zəif həlqə (PAM) -> təbii risk
        self.assertEqual(r(5, 4, 4, [('preventive', E), ('preventive', N), ('preventive', e.EFF_PARTIAL)])['score'], 80)
        # preventiv + detektiv ikisi də effektiv -> hər ölçü ayrıca azalır
        self.assertEqual(r(5, 4, 4, [('preventive', E), ('detective', E)])['score'], 20)
        # yalnız detektiv -> ehtimal təbii qalır
        res = r(5, 4, 4, [('detective', E)])
        self.assertEqual((res['probability'], res['impact']), (4, 2))
        # iki preventiv: biri effektiv, biri qismən -> ən zəifi (qismən) götürülür
        self.assertEqual(r(5, 4, 4, [('preventive', E), ('preventive', e.EFF_PARTIAL)])['probability'], 3)
        self.assertTrue(r(5, 4, 4, [])['no_controls'])
        self.assertEqual(r(5, 4, 4, [])['score'], 80)

    def test_expert_override(self):
        res = e.residual_risk(5, 4, 4, [('preventive', e.EFF_EFFECTIVE)], expert=(2, 3, 'əsaslandırma'))
        self.assertEqual((res['score'], res['mode']), (30, 'expert'))
        for bad in ((0, 3, 'x'), (2, 3, ''), (2.5, 3, 'x'), (2, 6, 'x')):
            with self.assertRaises(ValueError):
                e.residual_risk(5, 4, 4, [], expert=bad)

    def test_priority_and_sla_tables(self):
        self.assertEqual(e.SLA_DAYS, {'critical': 60, 'high': 120, 'medium': 210, 'low': 365, 'very_low': 365})
        self.assertTrue(e.PRIORITY_LABELS['critical'].startswith('P1'))
        self.assertTrue(e.PRIORITY_LABELS['very_low'].startswith('P4'))
