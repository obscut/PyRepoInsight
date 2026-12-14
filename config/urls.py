from django.urls import path
from analysis.views import dashboard, export

urlpatterns = [path("", dashboard), path("runs/<int:pk>/files.csv", export)]
