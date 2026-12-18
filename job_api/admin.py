from django.contrib import admin
from .models import Candidate
# Register your models here.

class CandidateAdmin(admin.ModelAdmin):
    list_display = ['first_name', 'last_name', 'status', 'assigned_reviewer']
    list_filter = ['status', 'assigned_reviewer']
    search_fields = ['first_name', 'last_name', 'email_address']

admin.site.register(Candidate, CandidateAdmin)
