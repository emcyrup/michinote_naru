from django import forms
from .models import Beneficiary, BeneficiaryOffice, Guardian, RecipientCertificate


class BeneficiaryForm(forms.ModelForm):
    """利用者の基本情報フォーム"""

    class Meta:
        model = Beneficiary
        fields = [
            'last_name', 'first_name',
            'last_name_kana', 'first_name_kana',
            'date_of_birth', 'gender',
            'disability_class', 'disability_type', 'is_severe', 'medical_care_level',
            'weekday_mon', 'weekday_tue', 'weekday_wed',
            'weekday_thu', 'weekday_fri', 'weekday_sat',
            'notes', 'status',
            'postal_code', 'address', 'mobile_phone', 'home_phone', 'school_name', 'grade',
            'admission_date', 'discharge_date', 'has_prior_records', 'cannot_pair', 'siblings', 'line_send_journal',
        ]
        widgets = {
            'date_of_birth': forms.DateInput(attrs={'type': 'date'}),
            'admission_date': forms.DateInput(attrs={'type': 'date'}),
            'discharge_date': forms.DateInput(attrs={'type': 'date'}),
            'notes': forms.Textarea(attrs={'rows': 3}),
        }
        labels = {
            'last_name': '姓', 'first_name': '名',
            'last_name_kana': '姓（かな）', 'first_name_kana': '名（かな）',
        }

    # 学校の住所など（学校マスタ School に入る。利用者には school_name と school（FK）が残る）
    school_postal_code = forms.CharField(max_length=8, required=False, label='学校の郵便番号')
    school_address = forms.CharField(max_length=200, required=False, label='学校の住所')
    school_phone = forms.CharField(max_length=20, required=False, label='学校の電話番号')
    school_dismissal = forms.CharField(max_length=8, required=False, label='下校時刻（既定）')

    def __init__(self, *args, facility=None, **kwargs):
        super().__init__(*args, **kwargs)
        # 「同じ時間にできない利用者」は同じ事業所の在籍中の人から（自分は除く）。事業所が分からなければ選べない
        if facility is None and self.instance.pk:
            facility = self.instance.facility
        self.facility = facility
        # 学校の住所の初期値：いま結びついている学校から
        school = self.instance.school if self.instance.pk and self.instance.school_id else None
        if school and not self.is_bound:
            self.fields['school_postal_code'].initial = school.postal_code
            self.fields['school_address'].initial = school.address
            self.fields['school_phone'].initial = school.phone
            self.fields['school_dismissal'].initial = school.dismissal_time.strftime('%H:%M') if school.dismissal_time else ''
        qs = Beneficiary.objects.filter(facility=facility, status=Beneficiary.STATUS_ACTIVE) if facility else Beneficiary.objects.none()
        if self.instance.pk:
            qs = qs.exclude(pk=self.instance.pk)
        for name in ('cannot_pair', 'siblings'):
            self.fields[name].queryset = qs.order_by('last_name_kana', 'first_name_kana')
            self.fields[name].required = False
        # 医療的ケア区分は請求を使う事業所の画面にだけ出る。欄が無い保存では今の値のまま
        self.fields['medical_care_level'].required = False

    def clean_medical_care_level(self):
        value = self.cleaned_data.get('medical_care_level')
        if value in (0, 3, 16, 32):
            return value
        return self.instance.medical_care_level if self.instance.pk else 0

    def save(self, commit=True):
        """学校名から学校マスタを引き、無ければ作って結びつける（住所などは入れた値があれば学校側を更新）"""
        from .models import School
        obj = super().save(commit=False)
        facility = obj.facility_id and obj.facility or self.facility
        name = School.normalize(self.cleaned_data.get('school_name'))
        obj.school_name = name
        if facility is not None and name:
            school, _created = School.remember(facility, name, self.cleaned_data.get('school_postal_code'),
                                               self.cleaned_data.get('school_address'), self.cleaned_data.get('school_phone'),
                                               dismissal_time=self.cleaned_data.get('school_dismissal'))
            obj.school = school
        else:
            obj.school = None
        if commit:
            obj.save()
            self.save_m2m()
        return obj


class GuardianForm(forms.ModelForm):
    """保護者情報フォーム"""

    class Meta:
        model = Guardian
        fields = [
            'last_name', 'first_name', 'kana', 'relation',
            'phone', 'phone2', 'email', 'is_primary', 'memo',
            'line_user_id', 'line_linked',
        ]
        labels = {
            'line_user_id': 'LINE User ID',
            'line_linked': 'LINE連携済みにする',
        }
        help_texts = {
            'line_user_id': '通常はWebhookで自動入力されます。テスト目的で手動入力も可能です。',
        }


class RecipientCertificateForm(forms.ModelForm):
    """受給者証フォーム"""

    class Meta:
        model = RecipientCertificate
        fields = [
            'certificate_number', 'granted_days', 'contract_days', 'monthly_cap',
            'addon_behavior1', 'addon_support1',
            'valid_from', 'valid_until',
            'municipality', 'municipality_code', 'support_office',
            'scanned_image',
        ]
        widgets = {
            'valid_from': forms.DateInput(attrs={'type': 'date'}),
            'valid_until': forms.DateInput(attrs={'type': 'date'}),
        }


class BeneficiaryOfficeForm(forms.ModelForm):
    """利用事業所（上限額管理の相手先）フォーム"""

    class Meta:
        model = BeneficiaryOffice
        fields = ['name', 'office_number', 'is_this_office', 'is_manager', 'address', 'phone', 'fax', 'contact_name', 'note', 'order']
        labels = {
            'name': '事業所名', 'office_number': '事業所番号',
            'is_this_office': '当施設', 'is_manager': '上限管理事業所',
        }
