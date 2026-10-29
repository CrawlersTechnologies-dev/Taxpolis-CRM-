from django.urls import path

from . import views

urlpatterns = [
    path('dev/people', views.PeopleView.as_view(), name='dev-people'),
    path('dev/view-as', views.ViewAsView.as_view(), name='dev-view-as'),
]
