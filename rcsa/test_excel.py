import io

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import override_settings
from openpyxl import load_workbook

from risk.models import Risk

from .models import Control, RiskControl, RiskSnapshot
from .test_flow import RcsaBase


class ExcelBase(RcsaBase):
    def template(self, user=None, prefill=False):
        res = self.api(user or self.validator).get('/api/rcsa/template/' + ('?prefill=1' if prefill else ''))
        self.assertEqual(res.status_code, 200)
        return load_workbook(io.BytesIO(res.content))

    def to_upload(self, wb, name='risklər.xlsx'):
        buf = io.BytesIO()
        wb.save(buf)
        return SimpleUploadedFile(name, buf.getvalue())

    def post_import(self, wb_or_file, user=None, dry_run=True, **kw):
        f = wb_or_file if isinstance(wb_or_file, SimpleUploadedFile) else self.to_upload(wb_or_file)
        return self.api(user or self.validator).post(
            '/api/rcsa/import/', {'file': f, 'dry_run': '1' if dry_run else '0'}, format='multipart')

    def good_workbook(self):
        wb = self.template()
        ws = wb['Risklər']
        ws.append(['Server otağına icazəsiz giriş', 'Qanun', 5, 4, 3, 'Təsirin azaldılması', '', 'Rüblük', '', 'ISO', self.inv_label()])
        ws.append(['Yamaqlanmamış zəifliklər', None, 4, 4, 4, 'Qarşısının alınması', None, None, None, None, self.inv_label()])
        wc = wb['Nəzarətlər']
        wc.append(['CTRL-005.1', 'MFA', 'Preventiv', 'Avtomatlaşdırılmış', 'owner1', 'Siyasət 4.4', '7.5', 'Sənəd', 'Konfiqurasiya baxışı', 'Aylıq'])
        wc.append([None, 'SIEM monitorinqi', 'Detektiv', 'Yarı-avtomatlaşdırılmış', None, None, None, None, None, None])
        wl = wb['Risk-Nəzarət']
        wl.append(['Server otağına icazəsiz giriş', 'CTRL-005.1'])
        wl.append(['Yamaqlanmamış zəifliklər', 'CTRL-005.1'])
        wl.append(['Yamaqlanmamış zəifliklər', 'CTRL-001'])   # avtomatik kod almış nəzarətə istinad (aşağıda təyin olunur)
        return wb

    def inv_label(self):
        return f'{self.inv.inventory_number} — {self.inv.product_name}'


class TemplateTests(ExcelBase):
    def test_permissions(self):
        for u in (self.owner1, self.plain, self.org_admin):
            self.assertEqual(self.api(u).get('/api/rcsa/template/').status_code, 403, u.username)
        self.assertEqual(self.api(self.superuser).get('/api/rcsa/template/').status_code, 200)

    def test_download_headers_and_structure(self):
        res = self.api(self.validator).get('/api/rcsa/template/')
        self.assertIn('spreadsheetml', res['Content-Type'])
        self.assertIn('attachment', res['Content-Disposition'])
        wb = load_workbook(io.BytesIO(res.content))
        self.assertEqual(wb.sheetnames, ['Təlimat', 'Risklər', 'Nəzarətlər', 'Risk-Nəzarət', 'Siyahılar'])
        self.assertEqual(wb['Siyahılar'].sheet_state, 'hidden')
        headers = [c.value for c in wb['Risklər'][1]]
        self.assertIn('Təyinat *', headers)
        self.assertIn('İnventar *', headers)
        kinds = {dv.type for dv in wb['Risklər'].data_validations.dataValidation}
        self.assertEqual(kinds, {'whole', 'list'})

    def test_national_reference_is_gone_and_framework_hidden_by_default(self):
        wb = self.template()
        texts = []
        for ws in wb.worksheets:
            for row in ws.iter_rows(values_only=True):
                texts.extend(str(v) for v in row if v)
        blob = ' '.join(texts).lower()
        self.assertNotIn('milli hüquqi', blob)
        self.assertNotIn('çərçivə', blob)

    @override_settings(RISK_SHOW_INTERNATIONAL_FRAMEWORK=True)
    def test_framework_column_appears_when_enabled(self):
        headers = [c.value for c in self.template()['Risklər'][1]]
        self.assertIn('Beynəlxalq çərçivə istinadı', headers)
        self.assertFalse(any('Milli' in (h or '') for h in headers))

    def test_prefill_contains_existing_data_and_blocks_formula_injection(self):
        evil = self.new_risk('=HYPERLINK("http://x")', 2, 2, 2)
        ctrl = self.new_control('CTRL-001', 'preventive', self.owner1, risks=[self.risk])
        wb = self.template(prefill=True)
        designations = [r[0] for r in wb['Risklər'].iter_rows(min_row=2, values_only=True) if r[0]]
        self.assertIn(self.risk.designation, designations)
        cell = next(c for row in wb['Risklər'].iter_rows(min_row=2) for c in row if c.value == evil.designation)
        self.assertEqual(cell.data_type, 's')
        self.assertEqual(wb['Nəzarətlər']['A2'].value, 'CTRL-001')
        self.assertEqual(wb['Nəzarətlər']['E2'].value, 'owner1')
        self.assertEqual(wb['Risk-Nəzarət']['B2'].value, 'CTRL-001')

    def test_prefill_roundtrip_is_idempotent(self):
        self.new_control('CTRL-001', 'preventive', self.owner1, risks=[self.risk])
        before = (Risk.objects.count(), Control.objects.count(), RiskControl.objects.count())
        res = self.post_import(self.template(prefill=True), dry_run=False)
        self.assertEqual(res.status_code, 200, res.content)
        s = res.json()['summary']
        self.assertEqual((s['risks']['created'], s['controls']['created'], s['links']['created']), (0, 0, 0))
        self.assertEqual((Risk.objects.count(), Control.objects.count(), RiskControl.objects.count()), before)


class ImportTests(ExcelBase):
    def test_only_catalog_admin(self):
        for u in (self.owner1, self.plain, self.org_admin):
            self.assertEqual(self.post_import(self.template(), user=u).status_code, 403, u.username)

    def test_dry_run_validates_but_saves_nothing(self):
        wb = self.good_workbook()
        wb['Nəzarətlər'].cell(row=3, column=1).value = 'CTRL-001'   # 2-ci nəzarətə kod ver ki, link bağlansın
        before = (Risk.objects.count(), Control.objects.count())
        res = self.post_import(wb)
        self.assertEqual(res.status_code, 200, res.content)
        body = res.json()
        self.assertTrue(body['dry_run'] and body['ok'])
        self.assertEqual(body['summary']['risks'], {'created': 2, 'updated': 0})
        self.assertEqual(body['summary']['controls'], {'created': 2, 'updated': 0})
        self.assertEqual(body['summary']['links']['created'], 3)
        self.assertEqual((Risk.objects.count(), Control.objects.count()), before)
        self.assertEqual(RiskControl.objects.count(), 0)

    def test_commit_creates_everything_then_second_run_updates(self):
        wb = self.good_workbook()
        wb['Nəzarətlər'].cell(row=3, column=1).value = 'CTRL-001'
        res = self.post_import(wb, dry_run=False)
        self.assertEqual(res.status_code, 200, res.content)
        risk = Risk.objects.get(designation='Server otağına icazəsiz giriş')
        self.assertEqual((risk.asset_value, risk.probability, risk.impact, risk.treatment_option), (5, 4, 3, 'mitigation'))
        self.assertEqual((risk.risk_degree, risk.risk_level), (60, 'critical'))
        self.assertEqual((risk.organization_id, risk.created_by_id, risk.inventory_id), (self.org.id, self.validator.id, self.inv.id))
        self.assertEqual(risk.international_framework, '', 'gizli sahə şablondan yazılmır')
        mfa = Control.objects.get(code='CTRL-005.1')
        self.assertEqual((mfa.owner_id, mfa.control_type, mfa.automation, mfa.frequency), (self.owner1.id, 'preventive', 'automated', 'monthly'))
        self.assertEqual(Control.objects.get(code='CTRL-001').control_type, 'detective')
        self.assertEqual(RiskControl.objects.filter(control=mfa).count(), 2)
        # təkrar yükləmə dublikat yaratmır
        res = self.post_import(wb, dry_run=False)
        s = res.json()['summary']
        self.assertEqual((s['risks']['created'], s['risks']['updated'], s['controls']['created'], s['links']['created'], s['links']['existing']), (0, 2, 0, 0, 3))
        self.assertEqual(Risk.objects.filter(designation='Server otağına icazəsiz giriş').count(), 1)

    def test_auto_codes_for_controls_without_id(self):
        self.new_control('CTRL-007', 'detective', None)
        wb = self.template()
        wb['Nəzarətlər'].append([None, 'Yeni 1', 'Preventiv', 'Manual', None, None, None, None, None, None])
        wb['Nəzarətlər'].append([None, 'Yeni 2', 'Korrektiv', 'Manual', None, None, None, None, None, None])
        self.assertEqual(self.post_import(wb, dry_run=False).status_code, 200)
        self.assertEqual(set(Control.objects.values_list('code', flat=True)), {'CTRL-007', 'CTRL-008', 'CTRL-009'})

    def test_import_triggers_auto_rcsa_cards_and_updates_snapshots(self):
        camp = self.start_campaign()
        wb = self.template()
        wb['Risklər'].append(['Yeni idxal riski', None, 3, 3, 3, 'Qəbul', None, None, None, None, self.inv_label()])
        self.assertEqual(self.post_import(wb, dry_run=False).status_code, 200)
        snap = RiskSnapshot.objects.get(campaign=camp, risk__designation='Yeni idxal riski')
        self.assertEqual((snap.natural_score, snap.no_controls), (27, True))
        # mövcud riskin yenilənməsi açıq kampaniyaya əks olunur
        wb2 = self.template()
        wb2['Risklər'].append([self.risk.designation, None, 5, 2, 2, 'Qəbul', None, None, None, None, self.inv_label()])
        self.assertEqual(self.post_import(wb2, dry_run=False).status_code, 200)
        self.assertEqual(RiskSnapshot.objects.get(campaign=camp, risk=self.risk).natural_score, 20)

    def errors_of(self, wb):
        res = self.post_import(wb)
        self.assertEqual(res.status_code, 400, res.content)
        return res.json()['errors']

    def test_risk_row_validation(self):
        wb = self.template()
        ws = wb['Risklər']
        inv = self.inv_label()
        ws.append(['', None, 3, 3, 3, 'Qəbul', None, None, None, None, inv])                       # 2: təyinat yox
        ws.append(['Sıfır', None, 0, 3, 3, 'Qəbul', None, None, None, None, inv])                  # 3: 0
        ws.append(['Altı', None, 6, 3, 3, 'Qəbul', None, None, None, None, inv])                   # 4: 6
        ws.append(['Kəsr', None, 2.5, 3, 3, 'Qəbul', None, None, None, None, inv])                 # 5: kəsr
        ws.append(['Mətn', None, 'çox', 3, 3, 'Qəbul', None, None, None, None, inv])               # 6: mətn
        ws.append(['Mənfi', None, -1, 3, 3, 'Qəbul', None, None, None, None, inv])                 # 7: mənfi
        ws.append(['Emal', None, 3, 3, 3, 'Bilinmir', None, None, None, None, inv])                # 8: emal
        ws.append(['İnv', None, 3, 3, 3, 'Qəbul', None, None, None, None, 'IS9999 — Yoxdur'])     # 9: inventar
        ws.append(['Dublikat', None, 3, 3, 3, 'Qəbul', None, None, None, None, inv])               # 10 ok
        ws.append(['dublikat', None, 3, 3, 3, 'Qəbul', None, None, None, None, inv])               # 11: təkrar
        rows = {e['row'] for e in self.errors_of(wb) if e['sheet'] == 'Risklər'}
        self.assertEqual(rows, {2, 3, 4, 5, 6, 7, 8, 9, 11})

    def test_whole_float_from_excel_is_accepted(self):
        wb = self.template()
        wb['Risklər'].append(['Tam ədəd', None, 3.0, 4.0, 5.0, 'Qəbul', None, None, None, None, self.inv_label()])
        self.assertEqual(self.post_import(wb).status_code, 200)

    def test_control_and_link_validation(self):
        wb = self.template()
        wc, wl = wb['Nəzarətlər'], wb['Risk-Nəzarət']
        wc.append(['CTRL-5', 'Pis kod', 'Preventiv', 'Manual', None, None, None, None, None, None])    # 2
        wc.append(['CTRL-010', '', 'Preventiv', 'Manual', None, None, None, None, None, None])         # 3 ad yox
        wc.append(['CTRL-011', 'Növ', 'Bilinmir', 'Manual', None, None, None, None, None, None])       # 4
        wc.append(['CTRL-012', 'İcra', 'Detektiv', 'Başqa', None, None, None, None, None, None])       # 5
        wc.append(['CTRL-013', 'Sahib', 'Detektiv', 'Manual', 'yoxdur', None, None, None, None, None])  # 6
        wc.append(['CTRL-014', 'Tezlik', 'Detektiv', 'Manual', None, None, None, None, None, 'Həftəlik'])  # 7
        wc.append(['CTRL-020', 'OK', 'Detektiv', 'Manual', None, None, None, None, None, None])        # 8 ok
        wc.append(['CTRL-020', 'Təkrar kod', 'Detektiv', 'Manual', None, None, None, None, None, None])  # 9
        wl.append(['Yoxdur riski', 'CTRL-020'])                                                          # 2
        wl.append([self.risk.designation, 'CTRL-999'])                                                   # 3
        wl.append([self.risk.designation, 'CTRL-020'])                                                   # 4 ok
        wl.append([self.risk.designation, 'CTRL-020'])                                                   # 5 təkrar
        errs = self.errors_of(wb)
        self.assertEqual({e['row'] for e in errs if e['sheet'] == 'Nəzarətlər'}, {2, 3, 4, 5, 6, 7, 9})
        self.assertEqual({e['row'] for e in errs if e['sheet'] == 'Risk-Nəzarət'}, {2, 3, 5})

    def test_owner_must_belong_to_own_org(self):
        wb = self.template()
        wb['Nəzarətlər'].append([None, 'Yad sahib', 'Detektiv', 'Manual', 'fvalidator', None, None, None, None, None])
        self.assertEqual(len(self.errors_of(wb)), 1)

    def test_all_or_nothing(self):
        wb = self.template()
        wb['Risklər'].append(['Düzgün risk', None, 3, 3, 3, 'Qəbul', None, None, None, None, self.inv_label()])
        wb['Risklər'].append(['Pis risk', None, 9, 3, 3, 'Qəbul', None, None, None, None, self.inv_label()])
        res = self.post_import(wb, dry_run=False)
        self.assertEqual(res.status_code, 400)
        self.assertFalse(Risk.objects.filter(designation='Düzgün risk').exists())

    def test_tampered_headers_and_missing_sheets(self):
        wb = self.template()
        wb['Risklər']['A1'] = 'Başqa başlıq'
        errs = self.errors_of(wb)
        self.assertIn('başlıq', errs[0]['message'].lower())
        from openpyxl import Workbook
        empty = Workbook()
        empty.active.title = 'Digər'
        self.assertIn('vərəqləri tapılmadı', self.errors_of(empty)[0]['message'])

    def test_file_level_checks(self):
        api = self.api(self.validator)
        post = lambda f: api.post('/api/rcsa/import/', {'file': f}, format='multipart')
        self.assertEqual(post(SimpleUploadedFile('a.csv', b'a,b')).status_code, 400)
        self.assertEqual(post(SimpleUploadedFile('a.xlsx', b'not a zip')).status_code, 400)
        self.assertEqual(post(SimpleUploadedFile('a.xlsx', b'PK\x03\x04junk')).status_code, 400)
        self.assertEqual(post(SimpleUploadedFile('a.xlsx', b'PK\x03\x04' + b'0' * (5 * 1024 * 1024 + 10))).status_code, 400)
        self.assertEqual(api.post('/api/rcsa/import/', {}, format='multipart').status_code, 400)

    def test_sheet_row_limit(self):
        wb = self.template()
        ws = wb['Risklər']
        for _ in range(2001):
            ws.append(['x', None, 1, 1, 1, 'Qəbul', None, None, None, None, self.inv_label()])
        errs = self.errors_of(wb)
        self.assertTrue(any('2000' in e['message'] for e in errs))

    def test_import_errors_are_capped(self):
        wb = self.template()
        for i in range(300):
            wb['Risklər'].append([f'R{i}', None, 0, 1, 1, 'Qəbul', None, None, None, None, self.inv_label()])
        errs = self.errors_of(wb)
        self.assertLessEqual(len(errs), 201)

    @override_settings(RISK_SHOW_INTERNATIONAL_FRAMEWORK=True)
    def test_framework_imported_only_when_enabled(self):
        wb = self.template()
        h = [c.value for c in wb['Risklər'][1]]
        row = [None] * len(h)
        row[h.index('Təyinat *')] = 'Çərçivəli risk'
        for name, v in (('Aktivin dəyəri (1-5) *', 3), ('Ehtimal (1-5) *', 3), ('Təsir (1-5) *', 3), ('Emal variantı *', 'Qəbul'),
                        ('İnventar *', self.inv_label()), ('Beynəlxalq çərçivə istinadı', 'ISO 27001 A.8.5')):
            row[h.index(name)] = v
        wb['Risklər'].append(row)
        self.assertEqual(self.post_import(wb, dry_run=False).status_code, 200)
        self.assertEqual(Risk.objects.get(designation='Çərçivəli risk').international_framework, 'ISO 27001 A.8.5')
