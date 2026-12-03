"""
Risk hesablama mühərriki (TT 4.5). Saf funksiyalardır - verilənlər bazasından asılı deyil.

  Təbii Risk        R = A x E x T                      (hər biri 1..5, maks. 125)
  Nəzarət effektivliyi  Sübut Qoruyucusu qaydası (sübutsuz / validasiyasız nəzarətə kredit verilmir)
  Qalıq Risk        Preventiv -> yalnız Ehtimal, Detektiv/Korrektiv -> yalnız Təsir (Double-Dipping qadağası),
                    Kombinə edilmiş -> kreditin yarısı ehtimala, yarısı təsirə. Minimum 1.
                    Bir neçə nəzarətdə "Ən Zəif Həlqə" HƏR ÖLÇÜ ÜZRƏ: qalıq ehtimal = ehtimala təsir edən nəzarətlərin
                    ən pisi (MAX), qalıq təsir = təsirə təsir edənlərin ən pisi; Qalıq Risk = A x E_qalıq x T_qalıq.
                    (İşçi reyestr Risk_Reyestri_RCSA_v25 ilə eyni məntiq.)
  Ekspert rejimi    Validator E/T-ni əl ilə daxil edir (məcburi əsaslandırma ilə).
"""
from dataclasses import dataclass

LEVEL_CRITICAL, LEVEL_HIGH, LEVEL_MEDIUM, LEVEL_LOW, LEVEL_VERY_LOW = 'critical', 'high', 'medium', 'low', 'very_low'
LEVEL_LABELS = {
    LEVEL_CRITICAL: 'Kritik', LEVEL_HIGH: 'Yüksək', LEVEL_MEDIUM: 'Orta', LEVEL_LOW: 'Aşağı', LEVEL_VERY_LOW: 'Çox aşağı',
}
LEVEL_ORDER = [LEVEL_VERY_LOW, LEVEL_LOW, LEVEL_MEDIUM, LEVEL_HIGH, LEVEL_CRITICAL]

EFF_NOT_ASSESSED = 'not_assessed'    # Qiymətləndirilməyib
EFF_INEFFECTIVE = 'ineffective'      # Effektiv deyil
EFF_NOT_TESTED = 'not_tested'        # Test edilməyib (sübut / test tarixi / validasiya yoxdur)
EFF_EFFECTIVE = 'effective'          # Effektiv
EFF_PARTIAL = 'partial'              # Qismən effektiv
EFFECTIVENESS_LABELS = {
    EFF_NOT_ASSESSED: 'Qiymətləndirilməyib', EFF_INEFFECTIVE: 'Effektiv deyil', EFF_NOT_TESTED: 'Test edilməyib',
    EFF_EFFECTIVE: 'Effektiv', EFF_PARTIAL: 'Qismən effektiv',
}

MIN_SCALE, MAX_SCALE = 1, 5

# Qalıq risk səviyyəsinə görə prioritet və emal SLA-sı (Siyahılar vərəqi: 60 / 120 / 210 / 365 gün)
PRIORITY_LABELS = {
    LEVEL_CRITICAL: 'P1 — Kritik (Təxirəsalınmaz)', LEVEL_HIGH: 'P2 — Yüksək', LEVEL_MEDIUM: 'P3 — Orta',
    LEVEL_LOW: 'P4 — Aşağı (Monitorinq)', LEVEL_VERY_LOW: 'P4 — Aşağı (Monitorinq)',
}
SLA_DAYS = {LEVEL_CRITICAL: 60, LEVEL_HIGH: 120, LEVEL_MEDIUM: 210, LEVEL_LOW: 365, LEVEL_VERY_LOW: 365}
ACCEPTANCE_AUTHORITY = {
    LEVEL_CRITICAL: 'Qəbul edilmir, mütləq aradan qaldırılmalıdır (7.4.1)',
    LEVEL_HIGH: 'Yalnız rəhbərliyin yazılı təsdiqi ilə qəbul edilə bilər (7.4.2)',
    LEVEL_MEDIUM: 'Risk sahibi tərəfindən əsaslandırma ilə qəbul edilə bilər (7.4.3)',
    LEVEL_LOW: 'Monitorinq altında saxlanılır (7.4.4)',
    LEVEL_VERY_LOW: 'Monitorinq altında saxlanılır (7.4.4)',
}
TYPE_COMBINED = 'combined'


@dataclass(frozen=True)
class Thresholds:
    critical_min: int = 64
    high_min: int = 36
    medium_min: int = 15
    low_min: int = 5
    credit_effective: int = 2
    credit_partial: int = 1


def is_valid_scale(value):
    """1..5 aralığında YALNIZ tam ədəd (kəsr, 0, mənfi, mətn, bool qəbul edilmir)."""
    return isinstance(value, int) and not isinstance(value, bool) and MIN_SCALE <= value <= MAX_SCALE


def natural_score(asset_value, probability, impact):
    return asset_value * probability * impact


def level_for(score, cfg=None):
    cfg = cfg or Thresholds()
    if score >= cfg.critical_min:
        return LEVEL_CRITICAL
    if score >= cfg.high_min:
        return LEVEL_HIGH
    if score >= cfg.medium_min:
        return LEVEL_MEDIUM
    if score >= cfg.low_min:
        return LEVEL_LOW
    return LEVEL_VERY_LOW


def control_effectiveness(design, operating, evidence_count, test_date, validated, test_method='inspection'):
    """
    Nəzarətin ümumi effektivliyi - "Sübut Qoruyucusu" (reyestr v25, RCSA!T sütunu ilə eyni):
      1) Dizayn və ya İcra «Qiymətləndirilməyib»                              -> Qiymətləndirilməyib (0 kredit)
      2) Dizayn «Adekvat deyil» və ya İcra «Effektiv deyil»                    -> Effektiv deyil      (0 kredit)
      3) İcra «Test edilməyib», test metodu seçilməyib, sübut / test tarixi
         yoxdur və ya 2-ci xətt «Təsdiqləndi» deməyibsə                         -> Test edilməyib      (0 kredit)
      4) Dizayn «Adekvat» + İcra «Effektiv» (hamısı təsdiqlənib)               -> Effektiv
      5) Digər təsdiqlənmiş hallar («Qismən adekvat», «Qismən effektiv»)       -> Qismən effektiv
    """
    if design == 'not_assessed' or operating == 'not_assessed':
        return EFF_NOT_ASSESSED
    if design == 'inadequate' or operating == 'ineffective':
        return EFF_INEFFECTIVE
    if operating == 'not_tested' or test_method in ('', 'none', None) or evidence_count < 1 or not test_date or not validated:
        return EFF_NOT_TESTED
    if design == 'adequate' and operating == 'effective':
        return EFF_EFFECTIVE
    return EFF_PARTIAL


def credit_for(effectiveness, cfg=None):
    cfg = cfg or Thresholds()
    if effectiveness == EFF_EFFECTIVE:
        return cfg.credit_effective
    if effectiveness == EFF_PARTIAL:
        return cfg.credit_partial
    return 0


def residual_for_control(probability, impact, control_type, credit):
    """
    Bir nəzarətin qalıq ehtimal / təsiri (Double-Dipping qadağası: eyni nəzarət hər iki ölçünü ikiqat azaltmır).
      Preventiv                 -> yalnız ehtimal      (E - kredit)
      Detektiv / Korrektiv      -> yalnız təsir        (T - kredit)
      Kombinə edilmiş           -> ehtimal: kredit // 2, təsir: yuxarı yuvarlaqlaşdırılmış kredit / 2
    Qalıq göstəricilər minimum 1-dir. Qaytarır: (qalıq_ehtimal, qalıq_təsir, ehtimala_təsir_edir, təsirə_təsir_edir)
    """
    p, i = probability, impact
    affects_p = control_type in ('preventive', TYPE_COMBINED)
    affects_i = control_type in ('detective', 'corrective', TYPE_COMBINED)
    if control_type == 'preventive':
        p = max(MIN_SCALE, probability - credit)
    elif control_type in ('detective', 'corrective'):
        i = max(MIN_SCALE, impact - credit)
    elif control_type == TYPE_COMBINED:
        p = max(MIN_SCALE, probability - credit // 2)
        i = max(MIN_SCALE, impact - (credit + 1) // 2)
    return p, i, affects_p, affects_i


def residual_risk(asset_value, probability, impact, controls, cfg=None, expert=None):
    """
    controls: [(control_type, effectiveness), ...]
    expert:   (E, T, justification) və ya None
    Qaytarır: dict(probability, impact, score, level, mode, no_controls)

    Aqreqasiya "Ən Zəif Həlqə" qaydası ilə ÖLÇÜ ÜZRƏ aparılır: qalıq ehtimal ehtimala təsir edən nəzarətlərin
    ən pisi (MAX), qalıq təsir təsirə təsir edənlərin ən pisidir; təsir edən nəzarət yoxdursa təbii dəyər qalır.
    Heç bir nəzarət yoxdursa qalıq risk = təbii risk (və "Nəzarətsiz risk" bayrağı).
    """
    cfg = cfg or Thresholds()
    no_controls = len(controls) == 0

    if expert is not None:
        e, t, justification = expert
        if not (is_valid_scale(e) and is_valid_scale(t)):
            raise ValueError('Ekspert ehtimal və təsir 1-5 arası tam ədəd olmalıdır.')
        if not (justification or '').strip():
            raise ValueError('Ekspert qiymətləndirmə üçün əsaslandırma qeydi məcburidir.')
        score = natural_score(asset_value, e, t)
        return dict(probability=e, impact=t, score=score, level=level_for(score, cfg), mode='expert', no_controls=no_controls)

    if no_controls:
        score = natural_score(asset_value, probability, impact)
        return dict(probability=probability, impact=impact, score=score, level=level_for(score, cfg), mode='none', no_controls=True)

    p_candidates, i_candidates = [], []
    for control_type, effectiveness in controls:
        p, i, affects_p, affects_i = residual_for_control(probability, impact, control_type, credit_for(effectiveness, cfg))
        if affects_p:
            p_candidates.append(p)
        if affects_i:
            i_candidates.append(i)
    p = max(p_candidates) if p_candidates else probability
    i = max(i_candidates) if i_candidates else impact
    score = natural_score(asset_value, p, i)
    return dict(probability=p, impact=i, score=score, level=level_for(score, cfg), mode='computed', no_controls=False)
