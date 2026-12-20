import csv

from django.http import Http404, HttpResponse
from django.shortcuts import render
from django.views.decorators.http import require_safe

from inventory.csv_utils import safe_csv_text
from workspace.access import business_access, owner_workshop, page_context

from .forms import PeriodForm
from .queries import CATEGORIES, REPORTS, business_period, collections_by_period, metrics, overview


@require_safe
@business_access(owner=True)
def report(request, category='overview', output='html'):
    if category not in CATEGORIES:
        raise Http404
    workshop = owner_workshop(request.user)
    form = PeriodForm({'period': 'today', **request.GET.dict()})
    period, summary, tables, chart = None, [], [], []
    if form.is_valid():
        period = business_period(form.cleaned_data['period'], start=form.cleaned_data['start'], end=form.cleaned_data['end'])
        if category == 'overview':
            summary = overview(workshop, period)
            chart = collections_by_period(workshop, period)
            tables = [metrics('Report overview', summary)]
        else:
            tables = REPORTS[category](workshop, period)
        if output == 'csv':
            response = HttpResponse(content_type='text/csv; charset=utf-8')
            response['Content-Disposition'] = f'attachment; filename="workshop-{category}-{period.start}.csv"'
            writer = csv.writer(response)
            writer.writerow(('Workshop report', CATEGORIES[category], period.start, period.end, 'Asia/Dhaka'))
            for section in tables:
                writer.writerow([safe_csv_text(section['title'])])
                writer.writerow(section['headers'])
                writer.writerows([safe_csv_text(value) for value in row] for row in section['rows'])
                writer.writerow([])
            return response
    displayed_chart = chart[-30:]
    context = page_context(
        request, reports_navigation=True, category=category, categories=CATEGORIES, title=CATEGORIES[category],
        form=form, period=period, summary=summary, tables=tables, chart=displayed_chart,
        chart_has_earlier_dates=len(chart) > len(displayed_chart),
        chart_max=max((amount for _, amount in displayed_chart), default=1) or 1, printable=output == 'print',
    )
    return render(request, 'reports/report.html', context, status=200 if form.is_valid() else 400)
