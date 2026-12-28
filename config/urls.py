
from django.contrib import admin
from django.urls import path, include
from django.views.generic import TemplateView
from django.conf import settings
from django.conf.urls.static import static
from rest_framework_simplejwt.views import TokenObtainPairView, TokenRefreshView
from job_api.auth_views import register
from job_api import views as job_views


urlpatterns = [
    path('', job_views.dashboard, name='dashboard'),
    path('dashboard/', job_views.dashboard, name='dashboard-page'),
    path('profile/', job_views.dashboard, name='profile'),
    path('resumes/status/', job_views.resume_statuses, name='resume-statuses'),
    path('resumes/events/', job_views.resume_status_events, name='resume-status-events'),
    path('tailor/', job_views.tailor_workspace, name='tailor-workspace'),
    path('resumes/<str:resume_id>/review/', job_views.resume_profile_review, name='resume-profile-review'),
    path('resumes/<str:resume_id>/download/', job_views.download_resume, name='resume-download'),
    path('accounts/register/', register, name='register'),
    path('accounts/', include('django.contrib.auth.urls')),
    path('api/token/', TokenObtainPairView.as_view(), name='token_obtain_pair'),
    path('api/token/refresh/', TokenRefreshView.as_view(), name='token_refresh'),
    path('admin/', admin.site.urls),
    path('api-auth/', include('rest_framework.urls')),
    path('api/',include('job_api.urls')),
]

urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)
