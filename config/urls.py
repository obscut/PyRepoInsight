from django.conf import settings
from django.urls import include, path
from django.views.static import serve

from analysis.views import dashboard, export

urlpatterns = [
    path("", dashboard),
    path("runs/<int:pk>/files.csv", export),
    path("app/", include("analysis.web.urls")),
]

# DEBUG=False 下由本机受控静态目录提供本地 CSS/JS（不外链 CDN）；
# 仅暴露 analysis/static 目录，不暴露源码、数据库或 var/。
if not settings.DEBUG:
    urlpatterns += [
        path("static/<path:path>", serve,
             {"document_root": str(settings.BASE_DIR / "analysis" / "static")}),
    ]
