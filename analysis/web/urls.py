"""F07 Web 操作台路由（命名空间 /app/）。

入口一览（数据均经 analysis.services.gateway 模块级函数）：
    /app/                                          数据总览（可切换快照）
    /app/snapshots/<uuid>/                         总览详情
    /app/snapshots/<uuid>/edges/                   缺陷关联（edges 表）
    /app/snapshots/<uuid>/changes/                 代码分析（changesets/files/functions）
    /app/snapshots/<uuid>/cases/                   静态案例列表（F12-cases-1，只读）
    /app/snapshots/<uuid>/cases/<case_id>/         案例详情（钻取关系 + Diff，只读）
    /app/snapshots/<uuid>/research/                统计分析（RQ1–RQ3 报告）
    /app/snapshots/<uuid>/exports/                 数据导出（产物清单）
    /app/snapshots/<uuid>/artifacts/<uuid>/        产物下载（open_artifact 校验归属）
    /app/repos/                                    仓库管理（快照列表/筛选/资格）
    /app/jobs/                                     任务列表 + 新建（POST，CSRF）
    /app/jobs/<uuid>/                              任务详情与进度
    /app/jobs/<uuid>/status/                       任务状态只读 JSON（GET 轮询）
    /app/jobs/<uuid>/retry/                        失败重试（POST，CSRF）
    /app/compare/                                  多仓并排比较（≥2 快照）
    /app/experiments/                              只读实验中心（三区块，离线产物 JSON）
    /app/experiments/<id>/                         单个实验三区块
    /app/experiments/<id>/<section>/               单区块（properties/dynamic/records）
"""
from django.urls import path

from analysis.web import experiment_views, views

app_name = "app"

urlpatterns = [
    path("", views.overview, name="overview"),
    path("experiments/", experiment_views.index, name="experiments"),
    path("experiments/<slug:experiment_id>/", experiment_views.detail,
         name="experiment-detail"),
    path("experiments/<slug:experiment_id>/<str:section>/", experiment_views.section,
         name="experiment-section"),
    path("snapshots/<uuid:snapshot_id>/", views.snapshot_detail, name="snapshot-detail"),
    path("snapshots/<uuid:snapshot_id>/edges/", views.edges, name="edges"),
    path("snapshots/<uuid:snapshot_id>/changes/", views.changes, name="changes"),
    path("snapshots/<uuid:snapshot_id>/cases/", views.cases, name="cases"),
    path("snapshots/<uuid:snapshot_id>/cases/<str:case_id>/", views.case_detail,
         name="case-detail"),
    path("snapshots/<uuid:snapshot_id>/research/", views.research, name="research"),
    path("snapshots/<uuid:snapshot_id>/exports/", views.exports, name="exports"),
    path("snapshots/<uuid:snapshot_id>/artifacts/<uuid:artifact_id>/",
         views.artifact_download, name="artifact-download"),
    path("repos/", views.repos, name="repos"),
    path("jobs/", views.jobs, name="jobs"),
    path("jobs/<uuid:job_id>/", views.job_detail, name="job-detail"),
    path("jobs/<uuid:job_id>/status/", views.job_status, name="job-status"),
    path("jobs/<uuid:job_id>/retry/", views.job_retry, name="job-retry"),
    path("compare/", views.compare, name="compare"),
]
