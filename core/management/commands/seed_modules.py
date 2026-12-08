from django.core.management.base import BaseCommand
from authentication.models import Organization
from core.models import Module, SubModule

class Command(BaseCommand):
    help = "Module/SubModule-ları code ilə yaradır (idempotent)"

    def handle(self, *args, **kwargs):
        risk_module, _ = Module.objects.update_or_create(
            code="risk",
            defaults={"title": "Risk Reyestr Sistemi", "url_endpoint": "risk"}  
        )
        SubModule.objects.update_or_create(
            module=risk_module, code="risk_register",
            defaults={"title": "Risk Reyestri", "url_endpoint": "list"}
        )
        SubModule.objects.update_or_create(
            module=risk_module, code="risk_view_table",
            defaults={"title": "Risk Cədvəli", "url_endpoint": "table"}
        )
        SubModule.objects.update_or_create(
            module=risk_module, code="risk_log",
            defaults={"title": "Risk Logları", "url_endpoint": "logs"}
        )
        # RCSA (Risk və nəzarətlərin özünüqiymətləndirilməsi). Alt-modulun adminləri = 2-ci xətt validatorları.
        rcsa_sub, _ = SubModule.objects.update_or_create(
            module=risk_module, code="rcsa",
            defaults={"title": "RCSA", "url_endpoint": "rcsa"}
        )
        rcsa_sub.permitted_organizations.add(*Organization.objects.all())

        # Loqlar (audit jurnalı). Kod ActivityLogViewSet.module_code ilə eyni olmalıdır.
        # Mövcud modulun adı/linki dəyişdirilməsin deyə yalnız yoxdursa yaradılır.
        Module.objects.get_or_create(
            code="activity_logs",
            defaults={"title": "Hərəkət tarixçəsi", "url_endpoint": "loqlar"}
        )

        Module.objects.update_or_create(
            code="bulletin",
            defaults={
                "title": "Elanlar lövhəsi",
                "description": "Sərəncamlar, fərmanlar, daxili qaydalar, xəbərlər və doğum günləri.",
                "url_endpoint": "elanlar",
                "is_public": True,  # sistemə daxil olan hər kəsə açıq
            }
        )

        # Təlimlər: iki alt modul - hər birinin girişi və admini AYRICA təyin olunur
        # (SubModule.permitted_users / SubModule.admin_users).
        trainings_module, _ = Module.objects.update_or_create(
            code="trainings",
            defaults={
                "title": "Təlimlər",
                "description": "Təlim videoları, quizlər və təlim statistikası.",
                "url_endpoint": "telimler",
                "is_public": True,  # sistemə daxil olan hər kəsə açıq
            }
        )
        SubModule.objects.update_or_create(
            module=trainings_module, code="training_materials",
            defaults={
                "title": "Təlim materialları",
                "description": "Təlim videolarına baxın, quizi tamamlayın və rəy bildirin.",
                "url_endpoint": "materiallar",
            }
        )
        SubModule.objects.update_or_create(
            module=trainings_module, code="training_statistics",
            defaults={
                "title": "Təlim statistikası",
                "description": "Kim hansı təlimə nə vaxt baxıb, quiz nəticələri və rəylər.",
                "url_endpoint": "statistika",
                # Təlimlər hamıya açıq olsa da, statistika yalnız icazəlilərə görünür
                "is_restricted": True,
            }
        )

        # Müraciətlər (ticket sistemi): hamıya açıq; kateqoriyalar tickets miqrasiyası ilə yaranır.
        tickets_module, _ = Module.objects.update_or_create(
            code="tickets",
            defaults={
                "title": "Texniki dəstək sistemi",
                "description": "Problem və sorğuları şöbələrə təyin edərək izləyin (ticket sistemi).",
                "url_endpoint": "muracietler",
                "is_public": True,
            }
        )
        # Qurum adminləri "Modul icazələri" səhifəsində modul admini təyin edə bilsin deyə
        # modul bütün qurumlara bağlanır (yeni qurumlar üçün tickets.apps signalı edir).
        tickets_module.permitted_organizations.add(*Organization.objects.all())

        # Təqvim: bayram/hüzn/əlamətdar günləri yalnız modulun admini (admin_users) daxil edir.
        # Hamıya açıq deyil - adi işçilər üçün kart görünmür, təqvim isə ana səhifədə hamıya görünür.
        calendar_module, _ = Module.objects.update_or_create(
            code="calendar",
            defaults={
                "title": "Təqvim",
                "description": "Bayram, hüzn və əlamətdar günlərin daxil edilməsi.",
                "url_endpoint": "teqvim",
                "is_public": False,
            }
        )
        # Qurum adminləri "Modul icazələri" səhifəsində təqvim adminini təyin edə bilsin deyə
        # modul bütün qurumlara bağlanır (yeni qurumlar üçün agenda.apps signalı edir).
        calendar_module.permitted_organizations.add(*Organization.objects.all())

        # Əməliyyatlar: hər kəs yalnız ÖZ əməliyyatlarını görür (API səviyyəsində məhdudlaşdırılıb).
        ops_module, created = Module.objects.get_or_create(
            code="operations",
            defaults={"title": "Əməliyyatlarım", "url_endpoint": "emeliyyatlar", "is_public": True},
        )
        if not created and not ops_module.is_public:
            ops_module.is_public = True
            ops_module.save(update_fields=["is_public"])

        # Təşkilati struktur: hamıya açıq; modul admini "Modul icazələri"ndə təyin olunur.
        structure_module, _ = Module.objects.update_or_create(
            code="structure",
            defaults={
                "title": "Təşkilati struktur",
                "description": "Şöbələr, əməkdaşlar, vəzifələr və əlaqə məlumatları.",
                "url_endpoint": "struktur",
                "is_public": True,
            }
        )
        structure_module.permitted_organizations.add(*Organization.objects.all())

        # Gündəlik yemək menyusu: hamıya açıq; menyu admini "Modul icazələri"ndə təyin olunur.
        meals_module, _ = Module.objects.update_or_create(
            code="meals",
            defaults={
                "title": "Yemək menyusu",
                "description": "Gündəlik yemək menyusu, bir gün əvvəl «yeyəcəyəm / yeməyəcəyəm» cavabı.",
                "url_endpoint": "yemek",
                "is_public": True,
            }
        )
        meals_module.permitted_organizations.add(*Organization.objects.all())

        self.stdout.write(self.style.SUCCESS("Modullar seed edildi."))