"""
いままでの個別支援計画（PDF・写真・エクセル）を取り込む画面。中身は importer.py

1. 子どもとファイルを選ぶ →「読み取る」（AI が欄に書き写す。元のファイルは利用者の書類に残す）
2. 読み取った内容を確かめて直す。「実施中」か「原案」かを選んで保存
"""
from django.contrib import messages
from django.contrib.auth.mixins import LoginRequiredMixin
from django.shortcuts import get_object_or_404, redirect, render
from django.views import View

from beneficiaries.models import Beneficiary, BeneficiaryDocument
from config.utils import to_int

from . import importer
from .forms import SupportPlanForm
from .models import SupportPlan


class PlanImportView(LoginRequiredMixin, View):
    def children(self, request):
        return Beneficiary.objects.filter(facility=request.user.facility, status=Beneficiary.STATUS_ACTIVE)

    def start(self, request, selected=None, status=200):
        return render(request, 'support_plans/import.html', {
            'beneficiaries': self.children(request), 'selected': selected, 'accept': importer.ACCEPT,
            'max_files': importer.MAX_FILES,
        }, status=status)

    def review(self, request, child, data, docs, form, kind='', errors=(), status=200):
        longs = data['long_goals'] + [{'content': '', 'target_date': None}]
        shorts = data['short_goals'] + [{k: '' for k, _, _ in importer.SHORT_COLS} for _ in range(2)]
        return render(request, 'support_plans/import_review.html', {
            'child': child, 'data': data, 'docs': docs, 'form': form, 'kind': kind, 'errors': errors, 'kinds': importer.KINDS,
            'texts': [(k, label, data[k]) for k, label in importer.PLAN_TEXTS],
            'longs': list(enumerate(longs[:importer.MAX_LONG])),
            'shorts': [(i, [(k, label, row[k]) for k, label, _ in importer.SHORT_COLS])
                       for i, row in enumerate(shorts[:importer.MAX_SHORT])],
            'weekly': [(k, label, data['weekly'].get(k) or {}) for k, label in importer.WEEKDAYS],
            'active_plans': SupportPlan.objects.filter(beneficiary=child, status=SupportPlan.STATUS_ACTIVE),
        }, status=status)

    def get(self, request):
        child = self.children(request).filter(pk=to_int(request.GET.get('beneficiary'), -1)).first()
        return self.start(request, child)

    def post(self, request):
        child = get_object_or_404(self.children(request), pk=to_int(request.POST.get('beneficiary'), -1))
        if request.POST.get('action') == 'save':
            return self.save(request, child)
        files = request.FILES.getlist('files')
        try:
            kept = importer.copies(files)
            data = importer.read(child, files)
        except importer.ReadError as e:
            messages.error(request, str(e))
            return self.start(request, child, status=400)
        docs = importer.keep_files(child, kept, request.user)
        if not data['title']:
            data['title'] = f'第{child.support_plans.count() + 1}期 個別支援計画'
        form = SupportPlanForm(facility=request.user.facility, initial={'title': data['title']})
        return self.review(request, child, data, docs, form)

    def save(self, request, child):
        ids = [to_int(v, -1) for v in request.POST.getlist('docs')]
        docs = list(BeneficiaryDocument.objects.filter(pk__in=ids, beneficiary=child, title=importer.DOC_TITLE).order_by('pk'))
        data = importer.from_post(request.POST)
        kind = request.POST.get('kind', '')
        form = SupportPlanForm(request.POST, facility=request.user.facility)
        errors = importer.problems(data, kind)
        if not form.is_valid():
            errors = [e for k, es in form.errors.items() if k != 'title' or data['title'] for e in es] + errors
        if errors:
            return self.review(request, child, data, docs, form, kind, errors, status=400)
        plan = importer.save(request.user.facility, child, data, kind, request.user, docs, form.cleaned_data.get('manager'))
        if kind == importer.KIND_ACTIVE:
            messages.success(request, f'{child.full_name} さんの「{plan.title}」を、実施中の計画として取り込みました。')
        else:
            messages.success(request, f'{child.full_name} さんの「{plan.title}」を、原案として取り込みました。会議・同意へ進めてください。')
        return redirect('support_plans:detail', pk=plan.pk)
