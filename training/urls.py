from django.urls import path

from . import views

app_name = 'training'

urlpatterns = [
    path('', views.TrainingListView.as_view(), name='list'),
    path('new/', views.TrainingEditView.as_view(), name='new'),
    path('<int:pk>/', views.TrainingDetailView.as_view(), name='detail'),
    path('<int:pk>/edit/', views.TrainingEditView.as_view(), name='edit'),
    path('<int:pk>/print/', views.TrainingPrintView.as_view(), name='print'),
    path('print/', views.TrainingYearPrintView.as_view(), name='print_year'),
]
