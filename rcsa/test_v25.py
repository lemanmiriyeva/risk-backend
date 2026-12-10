"""«Risk Reyestri RCSA v25» iş kitabının (Risklər reyestri + RCSA vərəqləri) idxalı."""
import datetime
import io

from django.core.files.uploadedfile import SimpleUploadedFile
from openpyxl import Workbook, load_workbook

from core.models import SubModule
from inventory.models import Inventory
from risk.models import Risk

from .models import Control, RiskControl
from .test_flow import RcsaBase

RISK_HEADERS = ['№', 'Risk ID', 'Sahə (domen)', 'Çərçivə istinadı\n(CIS / ISO 27001)', 'Risk ssenarisi\n(Səbəb/Zəiflik → Hadisə)',
                'Aktiv ID\n(İnventardan)', 'Aktivin\ndəyəri (1-5)', 'Təhdid (xülasə)', 'Uyğunsuzluq (zəiflik)', 'İT/təhlükəsizlik hadisəsi',
                'Mümkün fəsad', 'Ehtimal\n(1-5)', 'Təsir\n(1-5)', 'Təbii risk\nbalı', 'Təbii risk\nsəviyyəsi', 'Emal variantı',
                'Emal üsulu / nəzarət', 'İcraçı rol\n(Məsul struktur)', 'Risk statusu\n(Lifecycle)', 'CERT Təhdid Adı\n(threats.cert.gov.az)',
                'CERT\nTəhdid İD', 'Uyğunsuzluğun\nciddiliyi (6 səviyyə)', 'Qalıq ehtimal', 'Qalıq təsir', 'Qalıq risk\nbalı', 'Qalıq risk\nsəviyyəsi',
                'Aktiv adı\n(Avtomatik)', 'Riskin reallaşma\nfaktı (İnsident)', 'İnsident ID\n(Reallaşıbsa)', 'İnsidentə cavab\nssenarisi (Playbook)',
                'İnsidentə cavab\nüsulu və həlli (Plan)', 'Risk sahibi\n(Vəzifə)', 'Son baxış\ntarixi', 'Növbəti baxış\ntarixi']
RCSA_HEADERS = ['№', 'Risk ID', 'Sahə (domen)', 'Risk ssenarisi\n(Reyestrdən)', 'Təbii risk\nbalı', 'Təbii risk\nsəviyyəsi', 'Nəzarət ID\n(Control ID)',
                'Nəzarət tədbiri', 'Siyasət\n(bənd)', 'Min. Tələb\n(bənd)', 'Nəzarət tipi', 'Nəzarət sahibi\n(1-ci Xətt)']


def risk_row(n, code, asset='AST-001', scenario=None, prob=3, imp=4, treat='Riskin təsirini azaltma', cert='TH-117'):
    row = [None] * len(RISK_HEADERS)
    row[0], row[1], row[2], row[3] = n, code, 'Şəbəkə və Perimetr', 'CIS 12 / ISO A.8.22'
    row[4] = scenario or f'Ssenari {code}'
    row[5], row[7], row[8], row[11], row[12], row[15] = asset, 'Lateral hərəkət', 'Seqmentasiya yoxdur', prob, imp, treat
    row[16], row[17], row[18], row[20], row[21] = 'DMZ, VLAN', 'Şəbəkə üzrə məsul şəxs', 'Qiymətləndirilir', cert, 'çox yüksək'
    row[27], row[28], row[31], row[32] = 'Qeydə alınmayıb', '—', 'Şəbəkə sektorunun müdiri', datetime.datetime(2026, 9, 30)
    return row


def ctrl_row(n, risk, ctrl, ctype='Preventiv', title=None):
    row = [None] * len(RCSA_HEADERS)
    row[0], row[1], row[6], row[7], row[8], row[9], row[10], row[11] = n, risk, ctrl, title, '6.5.1', '7.1', ctype, 'Şəbəkə üzrə məsul şəxs'
    return row


def build(risks=(), rcsa=(), assets=((  'AST-001', 'Korporativ Şəbəkə', 4),)):
    wb = Workbook()
    wb.remove(wb.active)
    if risks is not None:
        ws = wb.create_sheet('Risklər reyestri')
        ws.append(RISK_HEADERS)
        for r in risks:
            ws.append(r)
    if rcsa is not None:
        ws = wb.create_sheet('RCSA')
        ws.append(['1. RİSK VƏ TƏBİİ RİSK'] + [None] * 11)
        ws.append(RCSA_HEADERS)
        for r in rcsa:
            ws.append(r)
    ws = wb.create_sheet('Aktivlər və Texnologiyalar')
    ws.append(['AKTİVLƏR İNVENTARI'])
    ws.append(['1. İNFORMASİYA AKTİVLƏRİ KATALOQU'])
    ws.append(['Aktiv ID', 'Aktivin adı', 'Aktiv sinfi', 'Aktiv növü', 'Domen', 'Sahib', 'Məxfilik\n(C: 1-5)', 'Tamlıq\n(I: 1-5)', 'Əlçatanlıq\n(A: 1-5)', 'Aktivin\ndəyəri (1-5)'])
    for code, name, cia in assets:
        ws.append([code, name, 'Dəstəkləyici', 'Şəbəkə', 'Şəbəkə', 'Rol', cia, 3, 2, None])   # J = düstur (cache yoxdur) -> MAX(G:I)
    ws = wb.create_sheet('CERT Kataloqu')
    for _ in range(3):
        ws.append([None])
    ws.append(['TH-İD', 'Təhdid adı'])
    ws.append(['TH-117', 'Lateral hərəkət (CERT)'])
    buf = io.BytesIO()
    wb.save(buf)
    return SimpleUploadedFile('Risk_Reyestri_RCSA.xlsx', buf.getvalue())


class V25ImportTests(RcsaBase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        Inventory.objects.create(product_name='Korporativ Şəbəkə', owner_type='aparat')

    def rcsa_import(self, f, dry_run=False, user=None):
        return self.api(user or self.validator).post('/api/rcsa/import/', {'file': f, 'dry_run': '1' if dry_run else '0'}, format='multipart')

    def risk_import(self, f, dry_run=False, user=None):
        return self.api(user or self.superuser).post('/api/risk/import/', {'file': f, 'dry_run': '1' if dry_run else '0'}, format='multipart')

    def two_risks(self):
        return build(
            risks=[risk_row(1, 'R-001'), risk_row(2, 'R-002', prob=5, imp=5)],
            rcsa=[ctrl_row(1, 'R-001', 'CTRL-001'), ctrl_row(2, 'R-002', 'CTRL-005.1', 'Detektiv'), ctrl_row(3, 'R-001', 'CTRL-005.1', 'Detektiv'),
                  ctrl_row(4, 'R-002', 'CTRL-006', 'Kombinə edilmiş (Prev+Det+Korr)', title='Xüsusi ad')])

    def test_both_sheets_land_in_risk_table_and_rcsa_with_links(self):
        res = self.rcsa_import(self.two_risks())
        self.assertEqual(res.status_code, 200, res.content)
        self.assertEqual(res.json()['summary']['risks'], {'created': 2, 'updated': 0})
        self.assertEqual(res.json()['summary']['controls'], {'created': 3, 'updated': 0})
        self.assertEqual(res.json()['summary']['links']['created'], 4)
        r1, r2 = Risk.objects.get(code='R-001'), Risk.objects.get(code='R-002')
        # Risk vərəqi -> risk cədvəli (asset dəyəri aktivlər vərəqindən: MAX(4,3,2)=4)
        self.assertEqual((r1.asset_value, r1.probability, r1.impact, r1.risk_degree), (4, 3, 4, 48))
        self.assertEqual((r2.risk_degree, r2.risk_level), (100, 'critical'))
        self.assertEqual((r1.domain, r1.cert_id, r1.cert_name, r1.severity, r1.lifecycle_status), ('Şəbəkə və Perimetr', 'TH-117', 'Lateral hərəkət (CERT)', 'çox yüksək', 'Qiymətləndirilir'))
        self.assertEqual(r1.treatment_option, 'mitigation')
        self.assertEqual(r1.standard_references, 'CIS 12 / ISO A.8.22')
        self.assertEqual(r1.last_review_date, datetime.date(2026, 9, 30))
        self.assertEqual(r1.incident_ref, '')
        # RCSA vərəqi -> nəzarət kataloqu + əlaqələr
        c = Control.objects.get(code='CTRL-005.1')
        self.assertEqual(c.control_type, 'detective')
        self.assertEqual(sorted(RiskControl.objects.filter(control=c).values_list('risk__code', flat=True)), ['R-001', 'R-002'])
        self.assertEqual(Control.objects.get(code='CTRL-006').title, 'Xüsusi ad')
        self.assertEqual(Control.objects.get(code='CTRL-006').control_type, 'combined')
        self.assertEqual(Control.objects.get(code='CTRL-001').title, 'DMZ, VLAN')   # ad boşdursa riskin «Emal üsulu»
        self.assertEqual(RiskControl.objects.filter(risk=r1).count(), 2)

    def test_dry_run_writes_nothing_and_reimport_updates(self):
        self.assertEqual(self.rcsa_import(self.two_risks(), dry_run=True).json()['summary']['risks']['created'], 2)
        self.assertEqual(Risk.objects.filter(code__startswith='R-').count(), 0)
        self.rcsa_import(self.two_risks())
        second = self.rcsa_import(self.two_risks()).json()['summary']
        self.assertEqual(second['risks'], {'created': 0, 'updated': 2})
        self.assertEqual(second['links'], {'created': 0, 'existing': 4})
        self.assertEqual(Risk.objects.filter(code__startswith='R-').count(), 2)

    def test_risk_page_upload_also_adds_rcsa_sheet_for_catalog_admin(self):
        res = self.risk_import(self.two_risks())
        self.assertEqual(res.status_code, 200, res.content)
        self.assertEqual(res.json()['summary']['risks']['created'], 2)
        self.assertEqual(res.json()['summary']['controls']['created'], 3)
        self.assertEqual(Control.objects.filter(code__startswith='CTRL-00').count(), 3)
        self.assertEqual(RiskControl.objects.count(), 4)

    def test_risk_page_upload_without_catalog_rights_only_processes_risk_sheet(self):
        from unittest import mock
        with mock.patch('rcsa.permissions.can_manage_catalog', return_value=False):
            res = self.risk_import(self.two_risks())
        self.assertEqual(res.status_code, 200, res.content)
        self.assertEqual(res.json()['summary']['risks']['created'], 2)
        self.assertEqual(Control.objects.filter(code__startswith='CTRL-00').count(), 0)
        self.assertEqual(RiskControl.objects.count(), 0)

    def test_rcsa_only_file_links_to_risks_already_in_register(self):
        self.risk_import(build(risks=[risk_row(1, 'R-001'), risk_row(2, 'R-002', prob=5, imp=5)], rcsa=None))
        res = self.rcsa_import(build(risks=None, rcsa=[ctrl_row(1, 'R-001', 'CTRL-001')]))
        self.assertEqual(res.status_code, 200, res.content)
        self.assertEqual(RiskControl.objects.get().risk.code, 'R-001')

    def test_errors_are_reported_and_nothing_written(self):
        bad = build(risks=[risk_row(1, 'R-001'), risk_row(2, 'R-002', asset='AST-999', prob=9), risk_row(3, 'R-003', treat='???')],
                    rcsa=[ctrl_row(1, 'R-001', 'CTRL-001'), ctrl_row(2, 'R-777', 'CTRL-002'), ctrl_row(3, 'R-001', 'XXX', 'Preventiv'),
                          ctrl_row(4, 'R-001', 'CTRL-003', 'Naməlum')])
        res = self.rcsa_import(bad)
        self.assertEqual(res.status_code, 400)
        msgs = ' | '.join(e['message'] for e in res.json()['errors'])
        for needle in ('AST-999', 'Ehtimal', 'Emal variantı', 'R-777', 'XXX', 'Nəzarət tipi'):
            self.assertIn(needle, msgs)
        self.assertEqual(Risk.objects.filter(code__startswith='R-').count(), 0)
        self.assertEqual(Control.objects.filter(code__startswith='CTRL-00').count(), 0)

    def test_risk_template_sheets_and_permissions(self):
        SubModule.objects.filter(code='risk_register').update(is_restricted=True)
        res = self.api(self.superuser).get('/api/risk/template/')
        self.assertEqual(res.status_code, 200)
        names = load_workbook(io.BytesIO(res.content)).sheetnames
        self.assertIn('Risklər', names)
        self.assertIn('Nəzarətlər', names)          # kataloq idarəçisi üçün RCSA vərəqləri də var
        from unittest import mock
        with mock.patch('rcsa.permissions.can_manage_catalog', return_value=False):
            names = load_workbook(io.BytesIO(self.api(self.superuser).get('/api/risk/template/').content)).sheetnames
        self.assertNotIn('Nəzarətlər', names)
        self.assertEqual(self.api(self.plain).get('/api/risk/template/').status_code, 403)
        self.assertEqual(self.risk_import(self.two_risks(), user=self.plain).status_code, 403)

    def test_rcsa_import_still_requires_catalog_admin(self):
        self.assertEqual(self.rcsa_import(self.two_risks(), user=self.plain).status_code, 403)
