from django.shortcuts import render, get_object_or_404, redirect
from django.http import JsonResponse, HttpResponse, Http404, StreamingHttpResponse
import os
from django.contrib.auth import authenticate, login, logout, update_session_auth_hash
from django.contrib.auth.decorators import login_required, user_passes_test
from django.views.decorators.http import require_POST
from django.views.decorators.cache import never_cache
from django.contrib.auth.models import User
from django.contrib import messages
from django.urls import reverse
from django.core.mail import send_mail
from main.email_utils import send_mail_async
from .audit import log_audit_event
from .models import AnimationVideo, AuditLog, Flipbook, Category, Announcement, Notification, VideoComment, FlipbookComment, UserProfile, StudentActivity, CalendarEvent, TeacherTask, PasswordResetCode, FlipbookQuiz, FlipbookQuestion, StudentQuizAttempt, FlipbookPageAudio, ContentTrackRecord, ValidStudent, MiniActivity, MiniActivityTrackRecord, MiniActivitySubmission
from .forms import AnimationVideoForm, FlipbookForm, AnnouncementForm, UserUpdateForm, UserProfileUpdateForm, CalendarEventForm, FlipbookQuizForm, FlipbookQuestionForm

import urllib.request
import urllib.parse
import json
from django.conf import settings
import re
from django.utils.text import slugify
from django.utils import timezone
from django.db.models import F, Q, Count, Max

GRADE_SECTIONS = {
    'Grade 1': ['FAITHFUL', 'HELPFUL', 'SIMPLE', 'CHARMING', 'LOYAL', 'CAREFUL'],
    'Grade 2': ['ADORABLE', 'FRIENDLY', 'JOYFUL', 'THOUGHTFUL', 'DELIGHTFUL'],
    'Grade 3': ['SMART', 'PUNCTUAL', 'POLITE', 'HUMBLE', 'BLISSFUL'],
    'Grade 4': ['RESILIENCE', 'HONEST', 'PERSEVERANCE', 'INNOVATIVE', 'OBEDIENT'],
    'Grade 5': ['EAGER', 'AMIABLE', 'COURTEOUS', 'CHEERFUL'],
    'Grade 6': ['RESPONSIBLE', 'EXCELLENT', 'COURAGEOUS', 'OPTIMISTIC'],
}

NEXT_GRADE_MAP = {
    'Grade 1': 'Grade 2',
    'Grade 2': 'Grade 3',
    'Grade 3': 'Grade 4',
    'Grade 4': 'Grade 5',
    'Grade 5': 'Grade 6',
    'Grade 6': 'Graduated',
}

def verify_recaptcha(request):
    recaptcha_response = request.POST.get('g-recaptcha-response')
    if not recaptcha_response:
        return False
        
    data = urllib.parse.urlencode({
        'secret': settings.RECAPTCHA_SECRET_KEY,
        'response': recaptcha_response
    }).encode('utf-8')
    
    req = urllib.request.Request('https://www.google.com/recaptcha/api/siteverify', data=data)
    try:
        with urllib.request.urlopen(req) as response:
            result = json.loads(response.read().decode('utf-8'))
            return result.get('success', False)
    except Exception:
        return False

# Helpers
def is_staff_or_teacher(user):
    return user.is_authenticated and (user.is_staff or (hasattr(user, 'profile') and user.profile.role == 'TEACHER'))

def is_super_admin(user):
    return user.is_authenticated and (user.is_superuser or (hasattr(user, 'profile') and user.profile.role == 'SUPER_ADMIN'))


def _save_page_audios(request, flipbook):
    """
    Reads page_count and audio_page_N files from POST/FILES and saves
    FlipbookPageAudio records for each page that has a submitted audio file.
    If a page already has audio and no new file is submitted, the old audio is kept.
    """
    try:
        page_count = int(request.POST.get('page_count', 0))
    except (ValueError, TypeError):
        page_count = 0

    if page_count <= 0:
        return

    # Build lookup of existing records
    existing = {pa.page_number: pa for pa in flipbook.page_audios.all()}

    for page_num in range(1, page_count + 1):
        file_key = f'audio_page_{page_num}'
        uploaded_file = request.FILES.get(file_key)
        if uploaded_file:
            if page_num in existing:
                pa = existing[page_num]
                # Delete old file from storage
                if pa.audio_file:
                    pa.audio_file.delete(save=False)
                pa.audio_file = uploaded_file
                pa.save()
            else:
                FlipbookPageAudio.objects.create(
                    flipbook=flipbook,
                    page_number=page_num,
                    audio_file=uploaded_file
                )



def _get_student_pending_mini_activities(user):
    """Return non-archived MiniActivity items for a student's grade/section not yet submitted."""
    if not user.is_authenticated or not hasattr(user, 'profile'):
        return MiniActivity.objects.none()
    profile = user.profile
    if profile.role != 'CLIENT' or not profile.grade_level or not (profile.section or '').strip():
        return MiniActivity.objects.none()
    return (
        MiniActivity.objects.filter(
            is_archived=False,
            grade_level=profile.grade_level,
            section__iexact=profile.section.strip(),
        )
        .exclude(submissions__student=user)
        .select_related('teacher')
        .order_by('-updated_at', '-created_at')
    )


def home(request):
    latest_announcement = None
    pending_mini_activities = MiniActivity.objects.none()
    if request.user.is_authenticated:
        announcements = Announcement.objects.filter(is_active=True, is_archived=False)
        if hasattr(request.user, 'profile'):
            profile = request.user.profile
            if profile.role == 'CLIENT':
                from django.db.models import Q
                grade_filter = Q(grade='All Grades')
                if profile.grade_level:
                    grade_filter |= Q(grade=profile.grade_level)
                announcements = announcements.filter(target_audience='Student').filter(grade_filter)
                pending_mini_activities = _get_student_pending_mini_activities(request.user)
            elif profile.role == 'TEACHER':
                announcements = announcements.filter(target_audience__in=['Student', 'Teacher'])
        latest_announcement = announcements.order_by('-created_at').first()
        
    return render(request, 'main/home.html', {
        'latest_announcement': latest_announcement,
        'pending_mini_activities': pending_mini_activities,
    })

def about(request):
    return render(request, 'main/about.html')

def support_us(request):
    return render(request, 'main/support_us.html')

@login_required(login_url='login')
def profile_view(request):
    if request.method == 'POST':
        if 'remove_pfp' in request.POST:
            request.user.profile.profile_picture.delete(save=True)
            messages.success(request, 'Profile picture removed successfully!')
            return redirect('profile')
            
        u_form = UserUpdateForm(request.POST, instance=request.user)
        p_form = UserProfileUpdateForm(request.POST, request.FILES, instance=request.user.profile)
        
        if u_form.is_valid() and p_form.is_valid():
            u_form.save()
            p_form.save()
            messages.success(request, 'Your profile has been updated successfully!')
            return redirect('profile')
        else:
            messages.error(request, 'Please correct the errors below.')
    else:
        u_form = UserUpdateForm(instance=request.user)
        p_form = UserProfileUpdateForm(instance=request.user.profile)
        
    # Achievements, trophies, and levels are strictly for student accounts (CLIENT)
    is_student = hasattr(request.user, 'profile') and request.user.profile.role == 'CLIENT'
    level_info = request.user.profile.get_level_info() if is_student else None
    badges_info = request.user.profile.get_badges_info() if is_student else []
    pending_activities_count = _get_student_pending_mini_activities(request.user).count() if is_student else 0

    context = {
        'u_form': u_form,
        'p_form': p_form,
        'level_info': level_info,
        'badges_info': badges_info,
        'is_student': is_student,
        'pending_activities_count': pending_activities_count,
    }
    return render(request, 'main/profile.html', context)

@login_required(login_url='login')
def edit_profile_view(request):
    if not hasattr(request.user, 'profile') or request.user.profile.role != 'CLIENT':
        return redirect('profile')

    if request.method == 'POST':
        if 'remove_pfp' in request.POST:
            request.user.profile.profile_picture.delete(save=True)
            messages.success(request, 'Profile picture removed successfully!')
            return redirect('edit_profile')
            
        u_form = UserUpdateForm(request.POST, instance=request.user)
        p_form = UserProfileUpdateForm(request.POST, request.FILES, instance=request.user.profile)
        
        if u_form.is_valid() and p_form.is_valid():
            u_form.save()
            p_form.save()
            messages.success(request, 'Your profile has been updated successfully!')
            return redirect('edit_profile')
        else:
            messages.error(request, 'Please correct the errors below.')
    else:
        u_form = UserUpdateForm(instance=request.user)
        p_form = UserProfileUpdateForm(instance=request.user.profile)
        
    context = {
        'u_form': u_form,
        'p_form': p_form,
    }
    return render(request, 'main/edit_profile.html', context)

@login_required
def verify_password_ajax(request):
    if request.method == 'POST':
        import json
        try:
            data = json.loads(request.body)
            password = data.get('password', '')
            user = authenticate(username=request.user.username, password=password)
            if user is not None:
                return JsonResponse({'success': True})
            else:
                return JsonResponse({'success': False, 'error': 'Incorrect password.'})
        except Exception as e:
            return JsonResponse({'success': False, 'error': str(e)})
    return JsonResponse({'success': False, 'error': 'Invalid request.'})

@login_required
def update_password_ajax(request):
    if request.method == 'POST':
        import json
        try:
            data = json.loads(request.body)
            new_password = data.get('new_password', '')
            confirm_password = data.get('confirm_password', '')
            
            if len(new_password) < 8:
                return JsonResponse({'success': False, 'error': 'Password must be at least 8 characters long.'})
            if new_password != confirm_password:
                return JsonResponse({'success': False, 'error': 'Passwords do not match.'})
                
            request.user.set_password(new_password)
            request.user.save()
            update_session_auth_hash(request, request.user) # Keep user logged in
            
            return JsonResponse({'success': True})
        except Exception as e:
            return JsonResponse({'success': False, 'error': str(e)})
    return JsonResponse({'success': False, 'error': 'Invalid request.'})

def faqs(request):
    return render(request, 'main/faqs.html')

from django.utils.timezone import now
from .context_processors import get_user_notifications

def notifications(request):
    if not request.user.is_authenticated:
        return redirect('login')

    notifications_list = get_user_notifications(request.user)

    # Update profile to mark all current notifications as viewed
    if hasattr(request.user, 'profile'):
        profile = request.user.profile
    else:
        from .models import UserProfile
        profile, _ = UserProfile.objects.get_or_create(user=request.user)

    profile.last_seen_notifications = now()
    profile.save(update_fields=['last_seen_notifications'])

    return render(request, 'main/notifications.html', {'notifications': notifications_list})


# Animation Videos CRUD

def video_list(request):
    category = request.GET.get('category')
    craft_category = request.GET.get('craft_category', 'All Categories')
    query = request.GET.get('q', '').strip()
    grade = request.GET.get('grade', 'All Grades')
    
    videos = AnimationVideo.objects.filter(is_archived=False, is_approved=True)
    
    is_client = request.user.is_authenticated and hasattr(request.user, 'profile') and request.user.profile.role == 'CLIENT'
    
    if is_client:
        user_grade = request.user.profile.grade_level
        if user_grade:
            from django.db.models import Q
            videos = videos.filter(Q(grade=user_grade) | Q(grade='All Grades'))
            grade = user_grade
    else:
        if grade and grade != 'All Grades':
            videos = videos.filter(grade=grade)
            
    if category:
        videos = videos.filter(category__name=category)
    
    if craft_category and craft_category != 'All Categories':
        videos = videos.filter(craft_category=craft_category)
    
    if query:
        videos = videos.filter(title__icontains=query)
        
    videos = videos.order_by('-created_at', '-id')
    return render(request, 'main/video_list.html', {'videos': videos, 'active': category, 'selected_grade': grade, 'selected_craft': craft_category})

def notify_content_published(obj, content_type='video'):
    """
    Creates a notification targeted to the specific grade of newly approved/uploaded content.
    Includes teacher's name, content title, grade, and direct clickable link.
    """
    author = getattr(obj, 'author', None)
    if author:
        author_name = f"{author.first_name} {author.last_name}".strip() or author.username
        if not author_name.lower().startswith('teacher'):
            teacher_name = f"Teacher {author_name}"
        else:
            teacher_name = author_name
    else:
        teacher_name = "Teacher"

    grade = getattr(obj, 'grade', 'All Grades') or 'All Grades'
    grade_label = "all grades" if grade == 'All Grades' else grade

    if content_type == 'video':
        title = "New Video Tutorial"
        message = f"{teacher_name} uploaded a new video tutorial \"{obj.title}\" for {grade_label}. Click to watch and start crafting!"
        icon = "Video"
        link_url = reverse('video_detail', args=[obj.pk])
    else:
        title = "New Flipbook Lesson"
        message = f"{teacher_name} uploaded a new flipbook tutorial \"{obj.title}\" for {grade_label}. Click to read and learn!"
        icon = "Book"
        link_url = reverse('flipbook_detail', args=[obj.pk])

    Notification.objects.create(
        title=title,
        message=message,
        icon=icon,
        link_url=link_url,
        grade=grade,
        target_audience='All'
    )


@login_required(login_url='login')
@user_passes_test(is_staff_or_teacher, login_url='home')
def video_create(request):
    form = AnimationVideoForm(request.POST or None, request.FILES or None)
    if form.is_valid():
        video = form.save(commit=False)
        video.author = request.user
        
        # If teacher, needs approval
        if request.user.profile.role == 'TEACHER':
            video.is_approved = False
            video.save()
            form.save_m2m()
            log_audit_event(request, 'create', video, {'source': 'dashboard', 'status': 'pending'})
            Notification.objects.create(
                title="New Video Pending Approval",
                message=f"Teacher {request.user.username} uploaded a video '{video.title}' ({video.grade}) that needs approval.",
                icon="Video",
                link_url="/dashboard/#pending-subtab-videos"
            )
            messages.info(request, 'Video uploaded! It will be visible once the Main Admin approves it.')
        else:
            video.is_approved = True
            video.save()
            form.save_m2m()
            log_audit_event(request, 'create', video, {'source': 'dashboard', 'status': 'approved'})
            notify_content_published(video, 'video')
        return redirect('/dashboard/#section-videos' if request.user.is_staff else 'video_list')
    return render(request, 'main/video_form.html', {'form': form, 'title': 'Add Video'})

@login_required(login_url='login')
@user_passes_test(is_staff_or_teacher, login_url='home')
def video_edit(request, pk):
    video = get_object_or_404(AnimationVideo, pk=pk)
    form = AnimationVideoForm(request.POST or None, request.FILES or None, instance=video)
    if form.is_valid():
        updated_video = form.save()
        log_audit_event(request, 'update', updated_video, {'source': 'dashboard'})
        return redirect('/dashboard/#section-videos' if request.user.is_staff else 'video_list')
    return render(request, 'main/video_form.html', {'form': form, 'title': 'Edit Video'})

@login_required(login_url='login')
@user_passes_test(is_staff_or_teacher, login_url='home')
def video_delete(request, pk):
    video = get_object_or_404(AnimationVideo, pk=pk)
    if request.method == 'POST':
        video.is_archived = True
        video.save()
        log_audit_event(request, 'archive', video, {'source': 'dashboard'})
        messages.success(request, 'Video archived successfully!')
        return redirect('/dashboard/#section-videos' if request.user.is_staff else 'video_list')
    return render(request, 'main/confirm_delete.html', {'object': video})

@login_required(login_url='login')
@user_passes_test(is_staff_or_teacher, login_url='home')
def video_restore(request, pk):
    video = get_object_or_404(AnimationVideo, pk=pk)
    if request.user.profile.role != 'SUPER_ADMIN' and video.author != request.user:
        messages.error(request, 'You do not have permission to do this.')
        return redirect('/dashboard/#section-archive')
    video.is_archived = False
    video.save()
    log_audit_event(request, 'restore', video, {'source': 'dashboard'})
    messages.success(request, 'Video restored successfully!')
    return redirect('/dashboard/#section-archive')
    
@login_required(login_url='login')
@user_passes_test(is_staff_or_teacher, login_url='home')
def video_permanent_delete(request, pk):
    video = get_object_or_404(AnimationVideo, pk=pk)
    if request.user.profile.role != 'SUPER_ADMIN' and video.author != request.user:
        messages.error(request, 'You do not have permission to do this.')
        return redirect('/dashboard/#section-archive')
    if request.method == 'POST':
        log_audit_event(request, 'delete', video, {'source': 'dashboard'})
        video.delete()
        messages.success(request, 'Video permanently deleted!')
        return redirect('/dashboard/#section-archive')
    return render(request, 'main/confirm_delete.html', {'object': video, 'permanent': True})

@login_required(login_url='login')
def video_detail(request, pk):
    video = get_object_or_404(AnimationVideo, pk=pk, is_archived=False)
    comments = video.comments.filter(is_archived=False)
    has_liked = request.user.is_authenticated and video.liked_by.filter(id=request.user.id).exists()
    is_completed = request.user.is_authenticated and StudentActivity.objects.filter(user=request.user, video=video).exists()
    
    # Get videos accessible to the user based on grade level (excluding current video)
    more_videos = AnimationVideo.objects.filter(is_archived=False, is_approved=True).exclude(pk=video.pk)
    if request.user.is_authenticated and hasattr(request.user, 'profile') and request.user.profile.role == 'CLIENT':
        user_grade = request.user.profile.grade_level
        if user_grade:
            from django.db.models import Q
            more_videos = more_videos.filter(Q(grade=user_grade) | Q(grade='All Grades'))

        # Track viewing record for student (only record one time; 1 content = 1 view)
        track_rec, created = ContentTrackRecord.objects.get_or_create(
            student=request.user,
            video=video,
            defaults={'view_count': 1, 'is_completed': is_completed}
        )
        if not created and is_completed and not track_rec.is_completed:
            track_rec.is_completed = True
            track_rec.save(update_fields=['is_completed'])
            
    more_videos = more_videos.order_by('-created_at')
    
    context = {
        'video': video,
        'comments': comments,
        'has_liked': has_liked,
        'is_completed': is_completed,
        'more_videos': more_videos
    }
    return render(request, 'main/video_detail.html', context)

@login_required(login_url='login')
def video_like(request, pk):
    video = get_object_or_404(AnimationVideo, pk=pk)
    user = request.user
    if video.liked_by.filter(id=user.id).exists():
        video.liked_by.remove(user)
        liked = False
    else:
        video.liked_by.add(user)
        liked = True
    
    if request.headers.get('x-requested-with') == 'XMLHttpRequest':
        return JsonResponse({
            'liked': liked,
            'count': video.liked_by.count()
        })
    return redirect('video_detail', pk=pk)

@login_required(login_url='login')
def video_comment(request, pk):
    video = get_object_or_404(AnimationVideo, pk=pk)
    if request.method == 'POST':
        name = request.POST.get('name', 'Anonymous').strip() or 'Anonymous'
        text = request.POST.get('text', '').strip()
        if text:
            VideoComment.objects.create(video=video, user=request.user, name=name, text=text)
    return redirect('video_detail', pk=pk)

@login_required(login_url='login')
def video_comment_delete(request, pk):
    comment = get_object_or_404(VideoComment, pk=pk)
    if request.user == comment.user or (hasattr(request.user, 'profile') and request.user.profile.role == 'SUPER_ADMIN'):
        comment.is_archived = True
        comment.save()
        messages.success(request, 'Comment deleted successfully.')
    else:
        messages.error(request, 'You are not authorized to delete this comment.')
    return redirect('video_detail', pk=comment.video.pk)


# Flipbooks CRUD

def flipbook_list(request):
    lang = request.GET.get('lang')
    if lang in ['en', 'tl']:
        request.session['flipbook_lang'] = lang
    else:
        lang = request.session.get('flipbook_lang', 'en')

    category = request.GET.get('category')
    craft_category = request.GET.get('craft_category', 'All Categories')
    query = request.GET.get('q', '').strip()
    grade = request.GET.get('grade', 'All Grades')
    
    flipbooks = Flipbook.objects.filter(is_archived=False, is_approved=True)
    
    is_client = request.user.is_authenticated and hasattr(request.user, 'profile') and request.user.profile.role == 'CLIENT'
    
    if is_client:
        user_grade = request.user.profile.grade_level
        if user_grade:
            from django.db.models import Q
            flipbooks = flipbooks.filter(Q(grade=user_grade) | Q(grade='All Grades'))
            grade = user_grade
    else:
        if grade and grade != 'All Grades':
            flipbooks = flipbooks.filter(grade=grade)
            
    if category:
        flipbooks = flipbooks.filter(category__name=category)
    
    if craft_category and craft_category != 'All Categories':
        flipbooks = flipbooks.filter(craft_category=craft_category)
    
    if query:
        from django.db.models import Q
        flipbooks = flipbooks.filter(Q(title__icontains=query) | Q(title_tl__icontains=query))
        
    flipbooks = flipbooks.order_by('-created_at', '-id')
    return render(request, 'main/flipbook_list.html', {
        'flipbooks': flipbooks,
        'active': category,
        'selected_grade': grade,
        'selected_craft': craft_category,
        'current_lang': lang
    })

@login_required(login_url='login')
def flipbook_detail(request, pk):
    lang = request.GET.get('lang')
    if lang in ['en', 'tl']:
        request.session['flipbook_lang'] = lang
    else:
        lang = request.session.get('flipbook_lang', 'en')

    flipbook = get_object_or_404(Flipbook, pk=pk, is_archived=False)
    comments = flipbook.comments.filter(is_archived=False)
    has_liked = request.user.is_authenticated and flipbook.liked_by.filter(id=request.user.id).exists()
    is_completed = request.user.is_authenticated and StudentActivity.objects.filter(user=request.user, flipbook=flipbook).exists()
    
    quiz = getattr(flipbook, 'quiz', None)
    quiz_questions = quiz.questions.all() if quiz else []
    quiz_attempt = None
    if quiz and request.user.is_authenticated:
        quiz_attempt = StudentQuizAttempt.objects.filter(user=request.user, quiz=quiz).order_by('-completed_at').first()

    active_audio_url = None
    if lang == 'tl' and flipbook.audio_file_tl:
        active_audio_url = flipbook.audio_file_tl.url
    elif flipbook.audio_file:
        active_audio_url = flipbook.audio_file.url

    silent_pages_list = flipbook.get_silent_pages_list()
    page_timestamps_list = flipbook.get_timestamps_list()

    # Build per-page audio map: {page_number: audio_url}
    page_audio_map = {}
    for pa in flipbook.page_audios.all():
        if pa.audio_file:
            page_audio_map[pa.page_number] = pa.audio_file.url

    # Track viewing record for student (only record one time; 1 content = 1 view)
    if request.user.is_authenticated and hasattr(request.user, 'profile') and request.user.profile.role == 'CLIENT':
        track_rec, created = ContentTrackRecord.objects.get_or_create(
            student=request.user,
            flipbook=flipbook,
            defaults={'view_count': 1, 'is_completed': is_completed}
        )
        if not created and is_completed and not track_rec.is_completed:
            track_rec.is_completed = True
            track_rec.save(update_fields=['is_completed'])

    context = {
        'flipbook': flipbook,
        'comments': comments,
        'has_liked': has_liked,
        'is_completed': is_completed,
        'quiz': quiz,
        'quiz_questions': quiz_questions,
        'quiz_attempt': quiz_attempt,
        'current_lang': lang,
        'active_audio_url': active_audio_url,
        'silent_pages_list': silent_pages_list,
        'page_timestamps_list': page_timestamps_list,
        'page_audio_map': page_audio_map,
        'has_page_audios': bool(page_audio_map),
    }
    return render(request, 'main/flipbook_detail.html', context)


@login_required(login_url='login')
@user_passes_test(is_staff_or_teacher, login_url='home')
def quiz_manage(request, pk):
    flipbook = get_object_or_404(Flipbook, pk=pk)
    quiz, created = FlipbookQuiz.objects.get_or_create(flipbook=flipbook, defaults={'title': f"Assessment: {flipbook.title}"})
    
    if request.method == 'POST':
        if 'save_quiz' in request.POST:
            quiz_form = FlipbookQuizForm(request.POST, instance=quiz)
            if quiz_form.is_valid():
                quiz_form.save()
                messages.success(request, 'Quiz settings updated successfully!')
                return redirect('quiz_manage', pk=pk)
        elif 'add_question' in request.POST:
            question_form = FlipbookQuestionForm(request.POST)
            if question_form.is_valid():
                question = question_form.save(commit=False)
                question.quiz = quiz
                question.save()
                messages.success(request, 'Question added successfully!')
                return redirect('quiz_manage', pk=pk)
    
    quiz_form = FlipbookQuizForm(instance=quiz)
    question_form = FlipbookQuestionForm(initial={'order': quiz.questions.count() + 1})
    questions = quiz.questions.all()
    
    context = {
        'flipbook': flipbook,
        'quiz': quiz,
        'questions': questions,
        'quiz_form': quiz_form,
        'question_form': question_form,
    }
    return render(request, 'main/quiz_manage.html', context)


@login_required(login_url='login')
@user_passes_test(is_staff_or_teacher, login_url='home')
def quiz_question_delete(request, pk):
    question = get_object_or_404(FlipbookQuestion, pk=pk)
    flipbook_pk = question.quiz.flipbook.pk
    question.delete()
    messages.success(request, 'Question deleted successfully!')
    return redirect('quiz_manage', pk=flipbook_pk)


@login_required
@require_POST
def submit_flipbook_quiz(request):
    try:
        data = json.loads(request.body)
        quiz_id = data.get('quiz_id')
        answers = data.get('answers', {})
        
        quiz = get_object_or_404(FlipbookQuiz, pk=quiz_id)
        questions = quiz.questions.all()
        total_questions = questions.count()
        
        if total_questions == 0:
            return JsonResponse({'status': 'error', 'message': 'Quiz has no questions.'}, status=400)
            
        correct_count = 0
        details = {}
        for q in questions:
            user_ans = str(answers.get(str(q.id)) or '').upper().strip()
            is_correct = (user_ans == q.correct_option)
            if is_correct:
                correct_count += 1
            details[q.id] = {
                'user_option': user_ans,
                'correct_option': q.correct_option,
                'is_correct': is_correct
            }
            
        score_pct = int((correct_count / total_questions) * 100)
        passed = score_pct >= quiz.pass_percentage
        
        already_passed = StudentQuizAttempt.objects.filter(user=request.user, quiz=quiz, passed=True).exists()
        
        StudentQuizAttempt.objects.create(
            user=request.user,
            quiz=quiz,
            score=correct_count,
            total_questions=total_questions,
            passed=passed
        )
        
        points_earned = 0
        if passed and not already_passed and hasattr(request.user, 'profile'):
            request.user.profile.points += 30
            request.user.profile.save()
            points_earned = 30
            
        return JsonResponse({
            'status': 'success',
            'score': correct_count,
            'total': total_questions,
            'percentage': score_pct,
            'passed': passed,
            'points_earned': points_earned,
            'total_points': request.user.profile.points if hasattr(request.user, 'profile') else 0,
            'details': details
        })
    except Exception as e:
        return JsonResponse({'status': 'error', 'message': str(e)}, status=500)

@login_required(login_url='login')
def flipbook_like(request, pk):
    flipbook = get_object_or_404(Flipbook, pk=pk)
    user = request.user
    if flipbook.liked_by.filter(id=user.id).exists():
        flipbook.liked_by.remove(user)
        liked = False
    else:
        flipbook.liked_by.add(user)
        liked = True

    if request.headers.get('x-requested-with') == 'XMLHttpRequest':
        return JsonResponse({
            'liked': liked,
            'count': flipbook.liked_by.count()
        })
    return redirect('flipbook_detail', pk=pk)

@login_required(login_url='login')
def flipbook_comment(request, pk):
    flipbook = get_object_or_404(Flipbook, pk=pk)
    if request.method == 'POST':
        name = request.POST.get('name', 'Anonymous').strip() or 'Anonymous'
        text = request.POST.get('text', '').strip()
        if text:
            FlipbookComment.objects.create(flipbook=flipbook, user=request.user, name=name, text=text)
    return redirect('flipbook_detail', pk=pk)

@login_required(login_url='login')
def flipbook_comment_delete(request, pk):
    comment = get_object_or_404(FlipbookComment, pk=pk)
    if request.user == comment.user or (hasattr(request.user, 'profile') and request.user.profile.role == 'SUPER_ADMIN'):
        comment.is_archived = True
        comment.save()
        messages.success(request, 'Comment deleted successfully.')
    else:
        messages.error(request, 'You are not authorized to delete this comment.')
    return redirect('flipbook_detail', pk=comment.flipbook.pk)

@login_required(login_url='login')
@user_passes_test(is_staff_or_teacher, login_url='home')
def flipbook_create(request):
    from .models import FlipbookPageAudio
    form = FlipbookForm(request.POST or None, request.FILES or None)
    if form.is_valid():
        flipbook = form.save(commit=False)
        flipbook.author = request.user
        
        if request.user.profile.role == 'TEACHER':
            flipbook.is_approved = False
            flipbook.save()
            form.save_m2m()
            log_audit_event(request, 'create', flipbook, {'source': 'dashboard', 'status': 'pending'})
            Notification.objects.create(
                title="New Flipbook Pending Approval",
                message=f"Teacher {request.user.username} uploaded a flipbook '{flipbook.title}' ({flipbook.grade}) that needs approval.",
                icon="Book",
                link_url="/dashboard/#pending-subtab-flipbooks"
            )
            messages.info(request, 'Flipbook uploaded! It will be visible once approved.')
        else:
            flipbook.is_approved = True
            flipbook.save()
            form.save_m2m()
            log_audit_event(request, 'create', flipbook, {'source': 'dashboard', 'status': 'approved'})
            notify_content_published(flipbook, 'flipbook')

        # Save per-page audio files
        _save_page_audios(request, flipbook)

        return redirect('/dashboard/#section-flipbooks' if request.user.is_staff else 'flipbook_list')
    return render(request, 'main/flipbook_form.html', {'form': form, 'title': 'Add Flipbook'})

@login_required(login_url='login')
@user_passes_test(is_staff_or_teacher, login_url='home')
def flipbook_edit(request, pk):
    from .models import FlipbookPageAudio
    flipbook = get_object_or_404(Flipbook, pk=pk)
    # Build existing page audio map for the template
    existing_page_audios = {pa.page_number: pa for pa in flipbook.page_audios.all()}
    form = FlipbookForm(request.POST or None, request.FILES or None, instance=flipbook)
    if form.is_valid():
        updated_flipbook = form.save()
        # Save per-page audio files
        _save_page_audios(request, updated_flipbook)
        log_audit_event(request, 'update', updated_flipbook, {'source': 'dashboard'})
        return redirect('/dashboard/#section-flipbooks' if request.user.is_staff else 'flipbook_list')
    return render(request, 'main/flipbook_form.html', {
        'form': form,
        'title': 'Edit Flipbook',
        'existing_page_audios': existing_page_audios,
    })

@login_required(login_url='login')
@user_passes_test(is_staff_or_teacher, login_url='home')
def flipbook_delete(request, pk):
    flipbook = get_object_or_404(Flipbook, pk=pk)
    if request.method == 'POST':
        flipbook.is_archived = True
        flipbook.save()
        log_audit_event(request, 'archive', flipbook, {'source': 'dashboard'})
        messages.success(request, 'Flipbook archived successfully!')
        return redirect('/dashboard/#section-flipbooks' if request.user.is_staff else 'flipbook_list')
    return render(request, 'main/confirm_delete.html', {'object': flipbook})

@login_required(login_url='login')
@user_passes_test(is_staff_or_teacher, login_url='home')
def flipbook_restore(request, pk):
    flipbook = get_object_or_404(Flipbook, pk=pk)
    if request.user.profile.role != 'SUPER_ADMIN' and flipbook.author != request.user:
        messages.error(request, 'You do not have permission to do this.')
        return redirect('/dashboard/#section-archive')
    flipbook.is_archived = False
    flipbook.save()
    log_audit_event(request, 'restore', flipbook, {'source': 'dashboard'})
    messages.success(request, 'Flipbook restored successfully!')
    return redirect('/dashboard/#section-archive')

@login_required(login_url='login')
@user_passes_test(is_staff_or_teacher, login_url='home')
def flipbook_permanent_delete(request, pk):
    flipbook = get_object_or_404(Flipbook, pk=pk)
    if request.user.profile.role != 'SUPER_ADMIN' and flipbook.author != request.user:
        messages.error(request, 'You do not have permission to do this.')
        return redirect('/dashboard/#section-archive')
    if request.method == 'POST':
        log_audit_event(request, 'delete', flipbook, {'source': 'dashboard'})
        flipbook.delete()
        messages.success(request, 'Flipbook permanently deleted!')
        return redirect('/dashboard/#section-archive')
    return render(request, 'main/confirm_delete.html', {'object': flipbook, 'permanent': True})

# Auth

@never_cache
def login_view(request, template_name='main/login.html'):
    if request.user.is_authenticated:
        if request.user.is_staff or getattr(getattr(request.user, 'profile', None), 'role', '') in ['TEACHER', 'SUPER_ADMIN']:
            return redirect('dashboard')
        return redirect('home')

    if request.method == 'POST':
        username = request.POST.get('username')
        password = request.POST.get('password')
        next_url = request.POST.get('next') or request.GET.get('next')
        
        if not verify_recaptcha(request):
            messages.error(request, 'CAPTCHA verification failed. Please try again.')
            return render(request, template_name, {'recaptcha_site_key': settings.RECAPTCHA_SITE_KEY})
            
        user = authenticate(request, username=username, password=password)
        if user:
            if template_name == 'main/teacher_login.html' and user.profile.role not in ['TEACHER', 'SUPER_ADMIN']:
                messages.error(request, 'Student accounts cannot log in through the Teacher portal.')
                return render(request, template_name)
            elif template_name == 'main/login.html' and user.profile.role != 'CLIENT':
                messages.error(request, 'Teacher and Admin accounts must log in through the Teacher portal.')
                return render(request, template_name)

            if not user.profile.is_approved and user.profile.role != 'SUPER_ADMIN':
                messages.error(request, 'Your account is pending approval from the Main Admin.')
                return render(request, template_name)
            
            login(request, user)
            log_audit_event(request, 'login', user, {'source': 'auth'}, target_label=user.username)
            
            if next_url:
                return redirect(next_url)
                
            return redirect('home')
        else:
            messages.error(request, 'Invalid username or password.')
    return render(request, template_name, {'recaptcha_site_key': settings.RECAPTCHA_SITE_KEY})

@never_cache
def register_view(request):
    if request.user.is_authenticated:
        return redirect('home')
    if request.method == 'POST':
        first_name = request.POST.get('first_name', '').strip()
        middle_name = request.POST.get('middle_name', '').strip()
        no_middle_name = request.POST.get('no_middle_name')
        suffix     = request.POST.get('suffix', '').strip()
        last_name  = request.POST.get('last_name', '').strip()
        email      = request.POST.get('email')
        raw_lrn = request.POST.get('lrn_number', '')
        lrn_number = re.sub(r'\D', '', raw_lrn) if raw_lrn else ''
        grade_level = request.POST.get('grade_level')
        section    = request.POST.get('section')
        username   = request.POST.get('username')
        password1  = request.POST.get('password1')
        password2  = request.POST.get('password2')

        # Clean up any soft-archived or unapproved/pending user records with matching email/username/LRN so re-registration is seamless
        if email:
            User.objects.filter(email__iexact=email, profile__is_archived=True).delete()
            User.objects.filter(email__iexact=email, profile__is_approved=False).delete()
        if username:
            User.objects.filter(username__iexact=username, profile__is_archived=True).delete()
            User.objects.filter(username__iexact=username, profile__is_approved=False).delete()
        if lrn_number:
            User.objects.filter(profile__lrn_number=lrn_number, profile__is_archived=True).delete()
            User.objects.filter(profile__lrn_number=lrn_number, profile__is_approved=False).delete()

        # If student exists in the official roster, enforce their registered credentials
        valid_student = ValidStudent.objects.filter(lrn_number=lrn_number).first() if lrn_number else None
        if valid_student:
            first_name = valid_student.first_name
            last_name = valid_student.last_name
            middle_name = valid_student.middle_name or ''
            no_middle_name = '1' if not valid_student.middle_name else None
            suffix = valid_student.suffix or ''
            grade_level = valid_student.grade_level
            section = valid_student.section

            # Roster confirms student belongs to school and needs to register an account.
            # Clean up any stale or test user profile with this LRN so registration proceeds without error.
            if not valid_student.is_registered or not valid_student.registered_user:
                User.objects.filter(profile__lrn_number=lrn_number).delete()

        if not no_middle_name and not middle_name:
            messages.error(request, 'Please enter your Middle Name or check "No Middle Name".')
        elif password1 != password2:
            messages.error(request, 'Passwords do not match.')
        elif len(password1) > 15:
            messages.error(request, 'Password must not exceed 15 characters.')
        elif not re.search(r'[a-zA-Z]', password1) or not re.search(r'[0-9]', password1) or not re.search(r'_', password1):
            messages.error(request, 'Password must contain a combination of letters, numbers, and an underscore.')
        elif not email or not email.lower().endswith('@gmail.com'):
            pass # Frontend will handle the warning display
        elif User.objects.filter(email__iexact=email, profile__is_approved=True, profile__is_archived=False).exists():
            messages.error(request, 'This Gmail account is already registered. Please use a different one.')
        elif User.objects.filter(username=username, profile__is_approved=True, profile__is_archived=False).exists():
            messages.error(request, 'Username already taken.')
        elif not lrn_number or not lrn_number.isdigit() or len(lrn_number) != 12:
            messages.error(request, 'LRN Number must be exactly 12 digits.')
        elif UserProfile.objects.filter(lrn_number=lrn_number, is_approved=True, is_archived=False).exists():
            messages.error(request, 'This LRN Number is already registered by another user. Please use a different one.')
        elif not section or (GRADE_SECTIONS.get(grade_level) and section.strip().upper() not in GRADE_SECTIONS.get(grade_level, []) and not re.match(r'^[1-3]$', section.strip())):
            messages.error(request, 'Please select a valid section for your grade level.')
        elif not verify_recaptcha(request):
            messages.error(request, 'CAPTCHA verification failed. Please prove you are human.')
        else:
            user = User.objects.create_user(username=username, email=email, password=password1)
            user.first_name = first_name
            user.last_name = last_name
            user.save()
            
            # Profile is automatically created by signal, just update it
            user.profile.lrn_number = lrn_number
            user.profile.suffix = suffix if suffix else None
            user.profile.middle_name = None if no_middle_name else middle_name
            if grade_level:
                user.profile.grade_level = grade_level
            if section:
                clean_sec_up = section.strip().upper()
                valid_secs = GRADE_SECTIONS.get(grade_level, [])
                if clean_sec_up in valid_secs:
                    user.profile.section = clean_sec_up
                elif re.match(r'^[1-3]$', section.strip()):
                    grade_match = re.search(r'\d+', grade_level) if grade_level else None
                    grade_num = grade_match.group() if grade_match else '1'
                    user.profile.section = f"{grade_num}-{section.strip()}"
                else:
                    user.profile.section = clean_sec_up
            user.profile.save()
            
            # Profile defaults to CLIENT, which is correct here
            # Set is_approved to False explicitly (although default is False)
            user.profile.is_approved = False
            user.profile.save()

            # Link with official ValidStudent roster record if present (pending admin approval)
            valid_record = ValidStudent.objects.filter(lrn_number=lrn_number).first()
            if valid_record:
                valid_record.is_registered = False
                valid_record.registered_user = user
                valid_record.save()
            
            log_audit_event(request, 'register', user, {'source': 'auth'}, target_label=user.username)
            
            # Notify Super Admin
            full_name_combined = f"{first_name} {user.profile.middle_name or ''} {last_name} {suffix or ''}".replace("  ", " ").strip()
            from main.models import Notification
            sec_name_display = user.profile.section or section
            grade_sec_text = f"for {grade_level} Section {sec_name_display}" if (grade_level and sec_name_display) else ""
            Notification.objects.create(
                title="New Student Registration",
                message=f"A new student account '{username}' ({full_name_combined}) {grade_sec_text} is pending approval.".strip(),
                icon="User",
                link_url="/dashboard/#pending-subtab-accounts"
            )
            
            # Send Email Notification to Student
            subject = "Welcome to Crafty Kids - Registration Received"
            website_link = request.build_absolute_uri('/')
            from main.email_utils import get_email_template
            text_body, html_body = get_email_template(
                title="Registration Received Successfully",
                greeting_name=f"{first_name} {last_name}".strip() or username,
                body_paragraphs=[
                    "Thank you for registering with Crafty Kids!",
                    f"This email confirms that your Gmail address ({email}) has been successfully used to register a new account on our platform.",
                    "For the safety and security of our students, all new accounts require review and approval by the Main Admin before you can log in. We will send you an email confirmation as soon as your account is approved."
                ],
                detail_rows=[
                    ("Registered Email", email),
                    ("Username", username),
                    ("Account Role", "Student"),
                    ("Account Status", "Pending Admin Approval")
                ],
                button_text="Visit Crafty Kids Platform",
                button_url=website_link
            )
            send_mail_async(subject, text_body, [email], html_message=html_body)
            
            messages.success(request, 'Registration successful! Please wait for the Main Admin to approve your account. We will send you an email if your account was approved, or denied.')
            return redirect('login')
            
    return render(request, 'main/register.html', {
        'form_data': request.POST if request.method == 'POST' else None,
        'recaptcha_site_key': settings.RECAPTCHA_SITE_KEY
    })

@never_cache
def teacher_register_view(request):
    if request.user.is_authenticated:
        return redirect('dashboard')
    if request.method == 'POST':
        first_name = request.POST.get('first_name', '').strip()
        middle_name = request.POST.get('middle_name', '').strip()
        no_middle_name = request.POST.get('no_middle_name')
        suffix     = request.POST.get('suffix', '').strip()
        last_name  = request.POST.get('last_name', '').strip()
        email      = request.POST.get('email')
        username   = request.POST.get('username')
        password1  = request.POST.get('password1')
        password2  = request.POST.get('password2')
        grade_level = request.POST.get('grade_level')

        # Clean up any soft-archived or unapproved/pending user records with matching email/username so re-registration is seamless
        if email:
            User.objects.filter(email__iexact=email, profile__is_archived=True).delete()
            User.objects.filter(email__iexact=email, profile__is_approved=False).delete()
        if username:
            User.objects.filter(username__iexact=username, profile__is_archived=True).delete()
            User.objects.filter(username__iexact=username, profile__is_approved=False).delete()

        if not no_middle_name and not middle_name:
            messages.error(request, 'Please enter your Middle Name or check "No Middle Name".')
        elif password1 != password2:
            messages.error(request, 'Passwords do not match.')
        elif len(password1) > 15:
            messages.error(request, 'Password must not exceed 15 characters.')
        elif not re.search(r'[a-zA-Z]', password1) or not re.search(r'[0-9]', password1) or not re.search(r'_', password1):
            messages.error(request, 'Password must contain a combination of letters, numbers, and an underscore.')
        elif not email or not email.lower().endswith('@gmail.com'):
            pass # Frontend will handle the warning display
        elif User.objects.filter(email__iexact=email, profile__is_approved=True, profile__is_archived=False).exists():
            messages.error(request, 'This Gmail account is already registered. Please use a different one.')
        elif User.objects.filter(username=username, profile__is_approved=True, profile__is_archived=False).exists():
            messages.error(request, 'Username already taken.')
        elif not verify_recaptcha(request):
            messages.error(request, 'CAPTCHA verification failed. Please prove you are human.')
        else:
            user = User.objects.create_user(username=username, email=email, password=password1)
            user.first_name = first_name
            user.last_name = last_name
            user.save()
            
            # Set role to TEACHER and is_approved to False
            user.profile.role = 'TEACHER'
            user.profile.is_approved = False
            user.profile.suffix = suffix if suffix else None
            user.profile.middle_name = None if no_middle_name else middle_name
            if grade_level:
                user.profile.grade_level = grade_level
            
            faculty_id = request.FILES.get('faculty_id')
            if faculty_id:
                user.profile.faculty_id_image = faculty_id
                
            user.profile.save()
            
            log_audit_event(request, 'register', user, {'source': 'teacher_auth'}, target_label=user.username)
            
            # Notify Super Admin
            full_name_combined = f"{first_name} {user.profile.middle_name or ''} {last_name} {suffix or ''}".replace("  ", " ").strip()
            Notification.objects.create(
                title="New Teacher Registration",
                message=f"A new teacher account '{username}' ({full_name_combined}) is pending approval.",
                icon="User",
                link_url="/dashboard/#pending-subtab-accounts"
            )
            
            # Send Email Notification to Teacher
            subject = "Welcome to Crafty Kids - Educator Registration Received"
            website_link = request.build_absolute_uri('/')
            from main.email_utils import get_email_template
            text_body, html_body = get_email_template(
                title="Educator Registration Received",
                greeting_name=f"{first_name} {last_name}".strip() or username,
                body_paragraphs=[
                    "Thank you for registering as an educator on Crafty Kids!",
                    f"This email confirms that your Gmail address ({email}) has been successfully used to register a Teacher account on our platform.",
                    "Teacher accounts require credential verification and approval by the Main Admin before activation. You will receive an email confirmation once your account has been reviewed."
                ],
                detail_rows=[
                    ("Registered Email", email),
                    ("Username", username),
                    ("Account Role", "Teacher / Educator"),
                    ("Account Status", "Pending Admin Approval")
                ],
                button_text="Visit Crafty Kids Platform",
                button_url=website_link
            )
            send_mail_async(subject, text_body, [email], html_message=html_body)
            
            messages.success(request, 'Registration successful! Please wait for the Main Admin to approve your account. We will send you an email if your account was approved, or denied.')
            return redirect('login')
            
    return render(request, 'main/teacher_register.html', {
        'form_data': request.POST if request.method == 'POST' else None,
        'recaptcha_site_key': settings.RECAPTCHA_SITE_KEY
    })

def logout_view(request):
    if request.user.is_authenticated:
        log_audit_event(request, 'logout', request.user, {'source': 'auth'}, target_label=request.user.username)
    logout(request)
    return redirect('home')


# Dashboard

# Dashboard

@login_required(login_url='login')
@user_passes_test(is_staff_or_teacher, login_url='home')
def dashboard(request):
    user_role = request.user.profile.role
    
    if user_role == 'SUPER_ADMIN':
        context = {
            'role': 'SUPER_ADMIN',
            'role_display': 'Main Admin',
            'total_videos':     AnimationVideo.objects.filter(is_archived=False).count(),
            'total_flipbooks':  Flipbook.objects.filter(is_archived=False).count(),
            'total_users':      User.objects.count(),
            'total_categories': Category.objects.count(),
            'pending_users':    User.objects.filter(profile__is_approved=False, is_active=True).exclude(profile__role='SUPER_ADMIN'),
            'pending_videos':   AnimationVideo.objects.filter(is_approved=False, is_archived=False),
            'pending_flipbooks': Flipbook.objects.filter(is_approved=False, is_archived=False),
            'recent_audit_logs': AuditLog.objects.select_related('actor', 'actor__profile').order_by('-created_at'),
            'all_videos':       AnimationVideo.objects.filter(is_archived=False).select_related('author', 'author__profile', 'category').order_by('-created_at'),
            'all_flipbooks':    Flipbook.objects.filter(is_archived=False).select_related('author', 'author__profile', 'category').order_by('-created_at'),
            'archived_videos':  AnimationVideo.objects.filter(is_archived=True).select_related('author', 'author__profile', 'category').order_by('-created_at'),
            'archived_flipbooks': Flipbook.objects.filter(is_archived=True).select_related('author', 'author__profile', 'category').order_by('-created_at'),
            'archived_video_comments': VideoComment.objects.filter(is_archived=True).order_by('-created_at'),
            'archived_flipbook_comments': FlipbookComment.objects.filter(is_archived=True).order_by('-created_at'),
            'users':            User.objects.filter(profile__is_archived=False).select_related('profile').order_by('-date_joined'),
            'archived_users':   User.objects.filter(profile__is_archived=True).select_related('profile').order_by('-date_joined'),
            'categories':       Category.objects.all(),
            'announcements':    Announcement.objects.filter(is_archived=False).order_by('-created_at'),
            'archived_announcements': Announcement.objects.filter(is_archived=True).order_by('-created_at'),
            'calendar_events':  CalendarEvent.objects.filter(is_archived=False).exclude(author__profile__role='TEACHER').select_related('author', 'author__profile').order_by('date'),
            'archived_events':  CalendarEvent.objects.filter(is_archived=True).exclude(author__profile__role='TEACHER').select_related('author', 'author__profile').order_by('date'),
            'roster_students':  ValidStudent.objects.all().select_related('registered_user', 'registered_user__profile').order_by('grade_level', 'section', 'last_name', 'first_name'),
            'total_roster':     ValidStudent.objects.count(),
            'roster_registered': ValidStudent.objects.filter(is_registered=True).count(),
            'roster_unregistered': ValidStudent.objects.filter(is_registered=False).count(),
            'grade_sections_json': json.dumps(GRADE_SECTIONS),
        }

        # Get set of already viewed pending IDs from session
        viewed_user_ids = set(request.session.get('viewed_pending_user_ids', []))
        viewed_video_ids = set(request.session.get('viewed_pending_video_ids', []))
        viewed_flipbook_ids = set(request.session.get('viewed_pending_flipbook_ids', []))

        from django.utils import timezone
        today = timezone.now().date()

        # Identify latest registration day among pending users
        latest_user = context['pending_users'].order_by('-date_joined').first()
        latest_user_date = latest_user.date_joined.date() if (latest_user and latest_user.date_joined) else None
        has_user_today = any(u.date_joined and u.date_joined.date() == today for u in context['pending_users'])
        target_user_date = today if has_user_today else latest_user_date

        # Mark all users who registered on the latest/same day and are not yet viewed as is_latest
        for u in context['pending_users']:
            u_date = u.date_joined.date() if u.date_joined else None
            is_same_day = (u_date is not None and target_user_date is not None and u_date == target_user_date)
            u.is_latest = bool(is_same_day and u.id not in viewed_user_ids)

        # Videos: find latest creation day
        latest_video = context['pending_videos'].order_by('-created_at').first()
        latest_video_date = latest_video.created_at.date() if (latest_video and latest_video.created_at) else None
        has_video_today = any(v.created_at and v.created_at.date() == today for v in context['pending_videos'])
        target_video_date = today if has_video_today else latest_video_date

        for v in context['pending_videos']:
            v_date = v.created_at.date() if v.created_at else None
            is_same_day = (v_date is not None and target_video_date is not None and v_date == target_video_date)
            v.is_latest = bool(is_same_day and v.id not in viewed_video_ids)

        # Flipbooks: find latest creation day
        latest_flipbook = context['pending_flipbooks'].order_by('-created_at').first()
        latest_flipbook_date = latest_flipbook.created_at.date() if (latest_flipbook and latest_flipbook.created_at) else None
        has_flipbook_today = any(f.created_at and f.created_at.date() == today for f in context['pending_flipbooks'])
        target_flipbook_date = today if has_flipbook_today else latest_flipbook_date

        for f in context['pending_flipbooks']:
            f_date = f.created_at.date() if f.created_at else None
            is_same_day = (f_date is not None and target_flipbook_date is not None and f_date == target_flipbook_date)
            f.is_latest = bool(is_same_day and f.id not in viewed_flipbook_ids)

        # Categorize pending accounts from Grade 1 Section 1-3 to Grade 6 Section 1-3, followed by Teachers
        pending_users_raw = {}
        grade_pending_counts = {
            'all': context['pending_users'].count(),
            'grade_1': 0,
            'grade_2': 0,
            'grade_3': 0,
            'grade_4': 0,
            'grade_5': 0,
            'grade_6': 0,
            'teachers': 0,
            'others': 0
        }

        for u in context['pending_users']:
            role = getattr(u.profile, 'role', '')
            section_val = (getattr(u.profile, 'section', '') or '').strip()
            grade_level_val = (getattr(u.profile, 'grade_level', '') or '').strip()

            if role == 'TEACHER':
                grade_pending_counts['teachers'] += 1
                if grade_level_val:
                    group_key = f"Teacher {grade_level_val}"
                    grade_cat = 'teachers'
                    grade_label = grade_level_val
                    section_label = 'Teacher'
                    display_title = f"{grade_level_val} Teacher"
                    badge_title = f"Teacher • {grade_level_val}"
                else:
                    group_key = 'Teachers'
                    grade_cat = 'teachers'
                    grade_label = 'Faculty'
                    section_label = 'Teacher'
                    display_title = 'Faculty Teacher'
                    badge_title = 'Teachers'
            else:
                # Student account: standard section format is "{grade}-{sec}", e.g. "1-1", "1-2", "1-3" ... "6-3"
                sec_match = re.match(r'^(\d+)-(\d+)$', section_val)
                if sec_match:
                    g_num = int(sec_match.group(1))
                    s_num = int(sec_match.group(2))
                    group_key = f"{g_num}-{s_num}"
                    grade_cat = f"grade_{g_num}"
                    grade_label = f"Grade {g_num}"
                    section_label = f"Section {g_num}-{s_num}"
                    display_title = f"Grade {g_num} • Section {g_num}-{s_num}"
                    badge_title = f"Section {g_num}-{s_num}"
                    if f"grade_{g_num}" in grade_pending_counts:
                        grade_pending_counts[f"grade_{g_num}"] += 1
                else:
                    # Fallback if section is just single digit e.g. "2" and grade_level is "Grade 4"
                    g_match = re.search(r'\d+', grade_level_val)
                    s_match = re.search(r'\d+', section_val)
                    g_num = int(g_match.group()) if g_match else None
                    s_num = int(s_match.group()) if s_match else None
                    if g_num and s_num:
                        group_key = f"{g_num}-{s_num}"
                        grade_cat = f"grade_{g_num}"
                        grade_label = f"Grade {g_num}"
                        section_label = f"Section {g_num}-{s_num}"
                        display_title = f"Grade {g_num} • Section {g_num}-{s_num}"
                        badge_title = f"Section {g_num}-{s_num}"
                        if f"grade_{g_num}" in grade_pending_counts:
                            grade_pending_counts[f"grade_{g_num}"] += 1
                    elif g_num and section_val:
                        clean_sec = section_val.strip()
                        clean_sec_upper = clean_sec.upper()
                        sec_display = clean_sec if clean_sec.lower().startswith('section') else f"Section {clean_sec}"
                        group_key = f"Grade {g_num} - {clean_sec_upper}"
                        grade_cat = f"grade_{g_num}"
                        grade_label = f"Grade {g_num}"
                        section_label = sec_display
                        display_title = f"Grade {g_num} • {sec_display}"
                        badge_title = sec_display
                        if f"grade_{g_num}" in grade_pending_counts:
                            grade_pending_counts[f"grade_{g_num}"] += 1
                    elif g_num:
                        group_key = f"Grade {g_num}"
                        grade_cat = f"grade_{g_num}"
                        grade_label = f"Grade {g_num}"
                        section_label = f"Grade {g_num}"
                        display_title = f"Grade {g_num}"
                        badge_title = f"Grade {g_num}"
                        if f"grade_{g_num}" in grade_pending_counts:
                            grade_pending_counts[f"grade_{g_num}"] += 1
                    else:
                        group_key = 'Others'
                        grade_cat = 'others'
                        grade_label = 'Others'
                        section_label = 'Other'
                        display_title = 'Other Accounts'
                        badge_title = 'Others'
                        grade_pending_counts['others'] += 1

            if group_key not in pending_users_raw:
                pending_users_raw[group_key] = {
                    'key': group_key,
                    'grade_cat': grade_cat,
                    'grade_label': grade_label,
                    'section_label': section_label,
                    'display_title': display_title,
                    'badge_title': badge_title,
                    'users': []
                }
            pending_users_raw[group_key]['users'].append(u)

        # Precise sort order:
        # Grade 1 (1-1, 1-2, 1-3)
        # Grade 2 (2-1, 2-2, 2-3)
        # Grade 3 (3-1, 3-2, 3-3)
        # Grade 4 (4-1, 4-2, 4-3)
        # Grade 5 (5-1, 5-2, 5-3)
        # Grade 6 (6-1, 6-2, 6-3)
        # Teachers (Teacher Grade 1 .. 6, General Teachers)
        # Others
        def get_group_sort_order(item):
            key = item['key']
            sec_m = re.match(r'^(\d+)-(\d+)$', key)
            if sec_m:
                return (1, int(sec_m.group(1)), int(sec_m.group(2)))
            named_m = re.match(r'^Grade (\d+) - (.+)$', key)
            if named_m:
                g_n = int(named_m.group(1))
                s_name = named_m.group(2).upper()
                sec_list = GRADE_SECTIONS.get(f"Grade {g_n}", [])
                idx = sec_list.index(s_name) + 1 if s_name in sec_list else 50
                return (1, g_n, idx)
            g_m = re.match(r'^Grade (\d+)$', key)
            if g_m:
                return (1, int(g_m.group(1)), 0)
            t_m = re.match(r'^Teacher Grade (\d+)$', key)
            if t_m:
                return (2, int(t_m.group(1)), 0)
            if key == 'Teachers':
                return (2, 99, 0)
            return (3, 99, 0)

        sorted_groups = sorted(pending_users_raw.values(), key=get_group_sort_order)
        for g in sorted_groups:
            g['has_latest'] = any(getattr(u, 'is_latest', False) for u in g['users'])
            g['latest_count'] = sum(1 for u in g['users'] if getattr(u, 'is_latest', False))
            g['user_ids'] = [u.id for u in g['users']]
            g['count'] = len(g['users'])
            g['slug'] = slugify(g['key'])
            g['latest_date'] = max((u.date_joined for u in g['users']), default=None)

        # Dict format for template backward compatibility
        pending_users_by_grade = {g['key']: g['users'] for g in sorted_groups}

        grade_latest_counts = {
            'all': sum(1 for u in context['pending_users'] if getattr(u, 'is_latest', False)),
            'grade_1': sum(1 for g in sorted_groups if g['grade_cat'] == 'grade_1' for u in g['users'] if getattr(u, 'is_latest', False)),
            'grade_2': sum(1 for g in sorted_groups if g['grade_cat'] == 'grade_2' for u in g['users'] if getattr(u, 'is_latest', False)),
            'grade_3': sum(1 for g in sorted_groups if g['grade_cat'] == 'grade_3' for u in g['users'] if getattr(u, 'is_latest', False)),
            'grade_4': sum(1 for g in sorted_groups if g['grade_cat'] == 'grade_4' for u in g['users'] if getattr(u, 'is_latest', False)),
            'grade_5': sum(1 for g in sorted_groups if g['grade_cat'] == 'grade_5' for u in g['users'] if getattr(u, 'is_latest', False)),
            'grade_6': sum(1 for g in sorted_groups if g['grade_cat'] == 'grade_6' for u in g['users'] if getattr(u, 'is_latest', False)),
            'teachers': sum(1 for g in sorted_groups if g['grade_cat'] == 'teachers' for u in g['users'] if getattr(u, 'is_latest', False)),
        }

        accounts_has_latest = any(g['has_latest'] for g in sorted_groups)
        videos_has_latest = any(getattr(v, 'is_latest', False) for v in context['pending_videos'])
        flipbooks_has_latest = any(getattr(f, 'is_latest', False) for f in context['pending_flipbooks'])

        pending_videos_by_grade = {
            'Grade 1': [],
            'Grade 2': [],
            'Grade 3': [],
            'Grade 4': [],
            'Grade 5': [],
            'Grade 6': [],
        }
        for v in context['pending_videos']:
            v_grade = v.grade
            if v_grade in pending_videos_by_grade:
                pending_videos_by_grade[v_grade].append(v)
            else:
                if 'All Grades & Others' not in pending_videos_by_grade:
                    pending_videos_by_grade['All Grades & Others'] = []
                pending_videos_by_grade['All Grades & Others'].append(v)

        pending_flipbooks_by_grade = {
            'Grade 1': [],
            'Grade 2': [],
            'Grade 3': [],
            'Grade 4': [],
            'Grade 5': [],
            'Grade 6': [],
        }
        for f in context['pending_flipbooks']:
            f_grade = f.grade
            if f_grade in pending_flipbooks_by_grade:
                pending_flipbooks_by_grade[f_grade].append(f)
            else:
                if 'All Grades & Others' not in pending_flipbooks_by_grade:
                    pending_flipbooks_by_grade['All Grades & Others'] = []
                pending_flipbooks_by_grade['All Grades & Others'].append(f)

        # Group announcements by grade
        announcements_by_grade = {
            'All Grades': [],
            'Grade 1': [],
            'Grade 2': [],
            'Grade 3': [],
            'Grade 4': [],
            'Grade 5': [],
            'Grade 6': [],
        }
        for ann in context['announcements']:
            a_grade = ann.grade
            if a_grade in announcements_by_grade:
                announcements_by_grade[a_grade].append(ann)
            else:
                announcements_by_grade['All Grades'].append(ann)

        context.update({
            'pending_user_groups': sorted_groups,
            'pending_users_by_grade': pending_users_by_grade,
            'pending_videos_by_grade': pending_videos_by_grade,
            'pending_flipbooks_by_grade': pending_flipbooks_by_grade,
            'announcements_by_grade': announcements_by_grade,
            'accounts_has_latest': accounts_has_latest,
            'videos_has_latest': videos_has_latest,
            'flipbooks_has_latest': flipbooks_has_latest,
            'grade_pending_counts': grade_pending_counts,
            'grade_latest_counts': grade_latest_counts,
        })
    else: # TEACHER
        from collections import defaultdict
        my_mini_activities_qs = (
            MiniActivity.objects.filter(teacher=request.user, is_archived=False)
            .prefetch_related('track_records__student__profile', 'submissions__student__profile')
            .order_by('-created_at')
        )
        my_mini_activities = list(my_mini_activities_qs)
        for act in my_mini_activities:
            subs_by_student = defaultdict(list)
            for sub in act.submissions.all():
                subs_by_student[sub.student_id].append(sub)
            for sid in subs_by_student:
                subs_by_student[sid].sort(key=lambda s: (s.attempt_number, s.submitted_at), reverse=True)

            tracks_by_student = {tr.student_id: tr for tr in act.track_records.all()}
            all_student_ids_for_act = set(tracks_by_student.keys()) | set(subs_by_student.keys())

            student_rows = []
            for sid in all_student_ids_for_act:
                tr = tracks_by_student.get(sid)
                subs = subs_by_student.get(sid, [])
                stu_obj = tr.student if tr else subs[0].student
                student_rows.append({
                    'student': stu_obj,
                    'open_count': tr.open_count if tr else 0,
                    'first_opened_at': tr.first_opened_at if tr else None,
                    'last_opened_at': tr.last_opened_at if tr else (subs[-1].submitted_at if subs else None),
                    'submissions': subs,
                    'submission_count': len(subs),
                    'latest_submission': subs[0] if subs else None,
                })
            student_rows.sort(
                key=lambda r: r['last_opened_at'] or act.created_at,
                reverse=True
            )
            act.opened_students_count = len(tracks_by_student)
            act.submitted_students_count = len(subs_by_student)
            act.total_submissions_count = sum(len(v) for v in subs_by_student.values())
            act.student_rows = student_rows

        context = {
            'role': 'TEACHER',
            'role_display': 'Teacher',
            'my_videos':    AnimationVideo.objects.filter(author=request.user, is_archived=False),
            'my_flipbooks': Flipbook.objects.filter(author=request.user, is_archived=False),
            'my_mini_activities': my_mini_activities,
            'archived_videos': AnimationVideo.objects.filter(author=request.user, is_archived=True).order_by('-created_at'),
            'archived_flipbooks': Flipbook.objects.filter(author=request.user, is_archived=True).order_by('-created_at'),
            'archived_mini_activities': MiniActivity.objects.filter(teacher=request.user, is_archived=True).order_by('-created_at'),
            'archived_video_comments': VideoComment.objects.filter(video__author=request.user, is_archived=True).order_by('-created_at'),
            'archived_flipbook_comments': FlipbookComment.objects.filter(flipbook__author=request.user, is_archived=True).order_by('-created_at'),
            'categories':   Category.objects.all(),
            'calendar_events': CalendarEvent.objects.filter(author=request.user, is_archived=False).select_related('author', 'author__profile').order_by('date'),
            'archived_events': CalendarEvent.objects.filter(author=request.user, is_archived=True).select_related('author', 'author__profile').order_by('date'),
            'grade_sections_json': json.dumps(GRADE_SECTIONS),
            'teacher_default_grade': getattr(request.user.profile, 'grade_level', '') or '',
        }

        def _get_student_group_meta(profile):
            section_val = (profile.section or '').strip() if profile else ''
            grade_level_val = (profile.grade_level or '').strip() if profile else ''
            sec_match = re.match(r'^(\d+)-(\d+)$', section_val)
            if sec_match:
                g_num = int(sec_match.group(1))
                s_num = int(sec_match.group(2))
                return (
                    f"{g_num}-{s_num}", f"grade_{g_num}", f"Grade {g_num}",
                    f"Section {g_num}-{s_num}", f"Grade {g_num} • Section {g_num}-{s_num}",
                    f"Section {g_num}-{s_num}", (1, g_num, s_num)
                )
            g_match = re.search(r'\d+', grade_level_val)
            s_match = re.search(r'\d+', section_val)
            g_num = int(g_match.group()) if g_match else None
            s_num = int(s_match.group()) if s_match else None
            if g_num and s_num:
                return (
                    f"{g_num}-{s_num}", f"grade_{g_num}", f"Grade {g_num}",
                    f"Section {g_num}-{s_num}", f"Grade {g_num} • Section {g_num}-{s_num}",
                    f"Section {g_num}-{s_num}", (1, g_num, s_num)
                )
            if g_num and section_val:
                clean_sec = section_val.strip()
                clean_sec_upper = clean_sec.upper()
                sec_display = clean_sec if clean_sec.lower().startswith('section') else f"Section {clean_sec}"
                sec_list = GRADE_SECTIONS.get(f"Grade {g_num}", [])
                sec_idx = sec_list.index(clean_sec_upper) + 1 if clean_sec_upper in sec_list else 50
                return (
                    f"Grade {g_num} - {clean_sec_upper}", f"grade_{g_num}", f"Grade {g_num}",
                    sec_display, f"Grade {g_num} • {sec_display}",
                    sec_display, (1, g_num, sec_idx)
                )
            if g_num:
                return (
                    f"Grade {g_num}", f"grade_{g_num}", f"Grade {g_num}",
                    f"Grade {g_num}", f"Grade {g_num}",
                    f"Grade {g_num}", (1, g_num, 99)
                )
            return ('Others', 'others', 'Others', 'Other', 'Other Students', 'Others', (3, 99, 99))

        # Teacher Track Records (Flipbooks, Videos, and Mini Activities)
        track_records_qs = ContentTrackRecord.objects.filter(
            Q(flipbook__author=request.user) | Q(video__author=request.user)
        ).select_related('student', 'student__profile', 'flipbook', 'video').order_by('-last_viewed_at')

        activity_tracks_qs = MiniActivityTrackRecord.objects.filter(
            activity__teacher=request.user
        ).select_related('student', 'student__profile', 'activity').order_by('-last_opened_at')

        teacher_subs_qs = MiniActivitySubmission.objects.filter(
            activity__teacher=request.user
        ).select_related('student', 'activity').order_by('-attempt_number', '-submitted_at')

        subs_lookup = defaultdict(list)
        for sub in teacher_subs_qs:
            subs_lookup[(sub.activity_id, sub.student_id)].append(sub)

        unified_records = []
        for rec in track_records_qs:
            unified_records.append({
                'record_type': 'flipbook' if rec.flipbook else 'video',
                'student': rec.student,
                'flipbook': rec.flipbook,
                'video': rec.video,
                'mini_activity': None,
                'submissions_list': [],
                'submission_count': 0,
                'open_count': rec.view_count,
                'is_completed': rec.is_completed,
                'last_viewed_at': rec.last_viewed_at,
            })

        seen_activity_pairs = set()
        for act_rec in activity_tracks_qs:
            pair = (act_rec.activity_id, act_rec.student_id)
            seen_activity_pairs.add(pair)
            stu_subs = subs_lookup.get(pair, [])
            unified_records.append({
                'record_type': 'activity',
                'student': act_rec.student,
                'flipbook': None,
                'video': None,
                'mini_activity': act_rec.activity,
                'submissions_list': stu_subs,
                'submission_count': len(stu_subs),
                'open_count': act_rec.open_count,
                'is_completed': len(stu_subs) > 0,
                'last_viewed_at': act_rec.last_opened_at,
            })

        for pair, stu_subs in subs_lookup.items():
            if pair not in seen_activity_pairs and stu_subs:
                latest_sub = stu_subs[0]
                unified_records.append({
                    'record_type': 'activity',
                    'student': latest_sub.student,
                    'flipbook': None,
                    'video': None,
                    'mini_activity': latest_sub.activity,
                    'submissions_list': stu_subs,
                    'submission_count': len(stu_subs),
                    'open_count': 1,
                    'is_completed': True,
                    'last_viewed_at': latest_sub.submitted_at,
                })

        unified_records.sort(key=lambda r: r['last_viewed_at'], reverse=True)

        track_groups_raw = {}
        track_grade_counts = {
            'all': 0,
            'grade_1': 0,
            'grade_2': 0,
            'grade_3': 0,
            'grade_4': 0,
            'grade_5': 0,
            'grade_6': 0,
            'others': 0,
        }
        total_tracked_views = 0
        all_tracked_student_ids = set()

        for rec in unified_records:
            student = rec['student']
            profile = getattr(student, 'profile', None)
            group_key, grade_cat, grade_label, section_label, display_title, badge_title, sort_order = _get_student_group_meta(profile)

            if group_key not in track_groups_raw:
                track_groups_raw[group_key] = {
                    'key': group_key,
                    'slug': slugify(group_key) or 'others',
                    'grade_cat': grade_cat,
                    'grade_label': grade_label,
                    'section_label': section_label,
                    'display_title': display_title,
                    'badge_title': badge_title,
                    'sort_order': sort_order,
                    'records': [],
                    'student_ids': set(),
                    'total_views': 0,
                    'latest_date': None,
                }
            
            g_dict = track_groups_raw[group_key]
            g_dict['records'].append(rec)
            g_dict['student_ids'].add(student.id)
            g_dict['total_views'] += 1
            if not g_dict['latest_date'] or rec['last_viewed_at'] > g_dict['latest_date']:
                g_dict['latest_date'] = rec['last_viewed_at']
            
            total_tracked_views += 1
            all_tracked_student_ids.add(student.id)

        sorted_track_groups = sorted(track_groups_raw.values(), key=lambda x: x['sort_order'])
        for g in sorted_track_groups:
            g['student_count'] = len(g['student_ids'])
            cat = g['grade_cat']
            if cat in track_grade_counts:
                track_grade_counts[cat] += g['student_count']
            else:
                track_grade_counts['others'] += g['student_count']

        track_grade_counts['all'] = len(all_tracked_student_ids)

        context.update({
            'track_records': unified_records,
            'track_record_groups': sorted_track_groups,
            'track_grade_counts': track_grade_counts,
            'total_tracked_students': len(all_tracked_student_ids),
            'total_tracked_views': total_tracked_views,
        })
        
    context['teacher_tasks'] = TeacherTask.objects.filter(user=request.user).order_by('created_at')
    
    # Add JSON events for the calendar javascript
    events_list = []
    for evt in context['calendar_events']:
        events_list.append({
            'title': evt.title,
            'date': evt.date.isoformat(),
            'type': evt.event_type,
            'description': evt.description,
            'image_url': evt.image.url if evt.image else ''
        })
        
    for task in context['teacher_tasks']:
        if task.due_date:
            events_list.append({
                'title': f"[Task] {task.title}",
                'date': task.due_date.isoformat(),
                'type': 'task',
                'description': f"Status: {task.status}",
                'image_url': ''
            })
            
    # Grade Promotion Structure & Aggregation
    from collections import defaultdict
    section_students_map = defaultdict(list)
    user_seen_lrns = set()

    # Query active approved students
    active_student_users = User.objects.filter(
        profile__role='CLIENT',
        profile__is_archived=False,
        profile__is_approved=True
    ).select_related('profile').order_by('last_name', 'first_name')

    for u in active_student_users:
        g = u.profile.grade_level or ''
        sec = (u.profile.section or '').strip().upper()
        if g and sec:
            if u.profile.lrn_number:
                user_seen_lrns.add(u.profile.lrn_number)
            section_students_map[(g, sec)].append({
                'type': 'user',
                'user_id': u.id,
                'username': u.username,
                'full_name': f"{u.first_name} {u.last_name}".strip() or u.username,
                'first_name': u.first_name,
                'last_name': u.last_name,
                'email': u.email,
                'lrn_number': u.profile.lrn_number or 'N/A',
                'grade_level': g,
                'section': sec,
                'is_registered': True,
                'status_label': 'Registered Account',
            })

    # Query ValidStudent roster records
    all_roster_students = ValidStudent.objects.all().select_related('registered_user', 'registered_user__profile').order_by('last_name', 'first_name')
    for s in all_roster_students:
        g = s.grade_level or ''
        sec = (s.section or '').strip().upper()
        if s.lrn_number and s.lrn_number not in user_seen_lrns:
            status_lbl = 'Registered Account' if s.is_registered else ('Pending Approval' if s.registered_user else 'Official Roster')
            section_students_map[(g, sec)].append({
                'type': 'roster',
                'roster_id': s.id,
                'user_id': s.registered_user_id if s.registered_user else None,
                'username': s.registered_user.username if s.registered_user else 'Unregistered',
                'full_name': s.full_name,
                'first_name': s.first_name,
                'last_name': s.last_name,
                'email': s.registered_user.email if s.registered_user else '',
                'lrn_number': s.lrn_number,
                'grade_level': g,
                'section': sec,
                'is_registered': s.is_registered,
                'status_label': status_lbl,
            })

    promotion_sections = []
    total_promotable_students = 0
    grade_student_counts = defaultdict(int)

    for grade_name, sec_names in GRADE_SECTIONS.items():
        for sec_name in sec_names:
            sec_upper = sec_name.upper()
            students = section_students_map.get((grade_name, sec_upper), [])
            count = len(students)
            total_promotable_students += count
            grade_student_counts[grade_name] += count
            next_g = NEXT_GRADE_MAP.get(grade_name, '')
            next_secs = GRADE_SECTIONS.get(next_g, [])
            default_dest_sec = next_secs[0] if next_secs else ''

            promotion_sections.append({
                'grade_level': grade_name,
                'grade_num': int(grade_name.replace('Grade ', '') if 'Grade ' in grade_name else 0),
                'section': sec_name,
                'section_key': f"{grade_name}::{sec_name}",
                'row_id': f"{grade_name.lower().replace(' ', '-')}-{sec_name.lower()}",
                'enrolled_count': count,
                'next_grade': next_g,
                'next_sections': next_secs,
                'default_dest_sec': default_dest_sec,
                'is_graduating': (grade_name == 'Grade 6'),
                'students': students,
            })

    context['promotion_sections'] = promotion_sections
    context['total_promotable_students'] = total_promotable_students
    context['grade_student_counts'] = dict(grade_student_counts)
    context['grade_promo_counts'] = {f'grade_{i}': grade_student_counts.get(f'Grade {i}', 0) for i in range(1, 7)}
    context['grade_6_student_count'] = grade_student_counts.get('Grade 6', 0)
    context['next_grade_map_json'] = json.dumps(NEXT_GRADE_MAP)
    context['grade_sections_map_json'] = json.dumps(GRADE_SECTIONS)

    context['events_json'] = json.dumps(events_list)
        
    return render(request, 'main/dashboard.html', context)

@login_required(login_url='login')
@user_passes_test(is_super_admin, login_url='home')
def approve_content(request, model_type, pk):
    if model_type == 'video':
        obj = get_object_or_404(AnimationVideo, pk=pk)
    elif model_type == 'flipbook':
        obj = get_object_or_404(Flipbook, pk=pk)
    else:
        return redirect('/dashboard/#section-pending')
        
    if request.method == 'POST':
        if model_type == 'video':
            AnimationVideo.objects.filter(pk=pk).update(is_approved=True)
            notify_content_published(obj, 'video')
        elif model_type == 'flipbook':
            Flipbook.objects.filter(pk=pk).update(is_approved=True)
            notify_content_published(obj, 'flipbook')
            
        log_audit_event(request, 'approve', obj, {'source': 'dashboard'})
        messages.success(request, f'{model_type.capitalize()} approved!')
        return redirect('/dashboard/#section-pending')
        
    return render(request, 'main/confirm_action.html', {
        'title': f'Approve {model_type.capitalize()}?',
        'icon': '✅',
        'message': f'You are about to approve the {model_type} "<strong>{obj.title}</strong>". It will be visible to all users.',
        'btn_text': 'Yes, Approve!',
        'is_destructive': False
    })

@login_required(login_url='login')
@user_passes_test(is_super_admin, login_url='home')
def approve_user(request, pk):
    user = get_object_or_404(User, pk=pk)
    role_display = user.profile.get_role_display() if hasattr(user, 'profile') else 'User'
    
    if request.method == 'POST':
        # Update profile attribute
        if hasattr(user, 'profile'):
            user.profile.is_approved = True
            user.profile.save()

            # Mark associated ValidStudent roster record as registered upon admin approval
            if user.profile.lrn_number:
                valid_student = ValidStudent.objects.filter(lrn_number=user.profile.lrn_number).first()
                if valid_student:
                    valid_student.is_registered = True
                    valid_student.registered_user = user
                    valid_student.save()
        
        # Update user staff status if teacher
        if hasattr(user, 'profile') and user.profile.role == 'TEACHER':
            user.is_staff = True
        user.save()
        
        # Send Email Notification to the Approved User
        if user.email:
            subject = "Account Approved - Crafty Kids"
            login_link = request.build_absolute_uri(reverse('login'))
            from main.email_utils import get_email_template
            text_body, html_body = get_email_template(
                title="Congratulations! Your Account is Approved",
                greeting_name=user.first_name or user.username,
                body_paragraphs=[
                    "Great news! Your account on Crafty Kids has been officially approved by the Main Admin.",
                    "You can now log in with your username and password to explore all interactive lessons, quizzes, videos, and learning modules."
                ],
                detail_rows=[
                    ("Username", user.username),
                    ("Email", user.email),
                    ("Role", role_display),
                    ("Account Status", "Active & Approved")
                ],
                button_text="Log In to Crafty Kids",
                button_url=login_link
            )
            send_mail_async(subject, text_body, [user.email], html_message=html_body)
        
        log_audit_event(request, 'approve', user, {'source': 'dashboard'}, target_label=user.username)
        messages.success(request, f'{role_display} {user.username} approved!')
        return redirect('/dashboard/#section-pending')
        
    return render(request, 'main/confirm_action.html', {
        'title': 'Approve Account?',
        'icon': '✅',
        'message': f'You are about to approve the {role_display} account for "<strong>{user.username}</strong>".',
        'btn_text': 'Yes, Approve!',
        'is_destructive': False
    })

@login_required(login_url='login')
@user_passes_test(is_super_admin, login_url='home')
def reject_user(request, pk):
    user = get_object_or_404(User, pk=pk)
    username = user.username
    role_display = user.profile.get_role_display() if hasattr(user, 'profile') else 'User'
    
    if request.method == 'POST':
        if hasattr(user, 'profile'):
            user.profile.is_archived = True
            user.profile.save()

            # Release associated ValidStudent roster record if rejected
            if user.profile.lrn_number:
                valid_student = ValidStudent.objects.filter(lrn_number=user.profile.lrn_number).first()
                if valid_student:
                    valid_student.is_registered = False
                    valid_student.registered_user = None
                    valid_student.save()
        user.is_active = False
        user.save()
        
        # Send Email Notification to User regarding rejection
        if user.email:
            subject = "Registration Status Update - CraftyKids"
            website_link = request.build_absolute_uri('/')
            full_name = f"{user.first_name} {user.last_name}".strip() or username
            message_body = (
                f"Hello {full_name},\n\n"
                f"We are writing to notify you that your registration request for CraftyKids ({username}) "
                f"was reviewed and has been declined by the Main Admin at this time.\n\n"
                f"Your registration details have been deactivated. If you wish to re-apply or create a new account, "
                f"you are welcome to submit a new registration using your email address ({user.email}) here:\n"
                f"{website_link}\n\n"
                f"Thank you,\n"
                f"CraftyKids Team"
            )
            send_mail_async(subject, message_body, [user.email])

        log_audit_event(request, 'archive', user, {'source': 'dashboard'}, target_label=username)
        messages.success(request, f'{role_display} {username} request denied and account archived.')
        return redirect('/dashboard/#section-pending')
        
    return render(request, 'main/confirm_action.html', {
        'title': 'Deny Account?',
        'icon': '🚫',
        'message': f'You are about to deny the {role_display} account for "<strong>{username}</strong>". It will be archived and hidden from users.',
        'btn_text': 'Yes, Deny!',
        'is_destructive': True
    })


@login_required(login_url='login')
@user_passes_test(is_super_admin, login_url='home')
def toggle_user_status(request, pk):
    if request.user.pk == pk:
        messages.error(request, "You cannot deactivate your own account.")
        return redirect('/dashboard/#section-users')
    
    user = get_object_or_404(User, pk=pk)
    user.is_active = not user.is_active
    user.save()
    
    action = 'restore' if user.is_active else 'archive'
    log_audit_event(request, action, user, {'source': 'dashboard'}, target_label=user.username)
    status_str = "activated" if user.is_active else "deactivated"
    messages.success(request, f'User {user.username} has been {status_str}.')
    return redirect('/dashboard/#section-users')

@login_required(login_url='login')
@user_passes_test(is_super_admin, login_url='home')
def delete_user(request, pk):
    if request.method == 'POST':
        if request.user.pk == pk:
            messages.error(request, "You cannot archive your own account.")
            return redirect('/dashboard/#section-users')
            
        user = get_object_or_404(User, pk=pk)
        username = user.username
        
        if hasattr(user, 'profile'):
            user.profile.is_archived = True
            user.profile.save()

            # Release associated ValidStudent roster record if rejected
            if user.profile.lrn_number:
                valid_student = ValidStudent.objects.filter(lrn_number=user.profile.lrn_number).first()
                if valid_student:
                    valid_student.is_registered = False
                    valid_student.registered_user = None
                    valid_student.save()
        user.is_active = False
        user.save()
        
        log_audit_event(request, 'archive', user, {'source': 'dashboard'}, target_label=username)
        messages.success(request, f'User {username} archived successfully.')
    return redirect('/dashboard/#section-users')

@login_required(login_url='login')
@user_passes_test(is_super_admin, login_url='home')
def user_restore(request, pk):
    user = get_object_or_404(User, pk=pk)
    if hasattr(user, 'profile'):
        user.profile.is_archived = False
        user.profile.save()
    user.is_active = True
    user.save()
    
    log_audit_event(request, 'restore', user, {'source': 'dashboard'}, target_label=user.username)
    messages.success(request, f'User {user.username} restored successfully!')
    return redirect('/dashboard/#section-archive')

@login_required(login_url='login')
@user_passes_test(is_super_admin, login_url='home')
def user_permanent_delete(request, pk):
    user = get_object_or_404(User, pk=pk)
    if request.method == 'POST':
        if request.user.pk == pk:
            messages.error(request, "You cannot delete your own account.")
            return redirect('/dashboard/#section-archive')
        username = user.username
        user_email = user.email
        full_name = f"{user.first_name} {user.last_name}".strip() or username

        # Send Email Notification to User before permanent deletion
        if user_email:
            subject = "Account Deletion Notice - CraftyKids"
            website_link = request.build_absolute_uri('/')
            message_body = (
                f"Hello {full_name},\n\n"
                f"This email is to inform you that your CraftyKids account (username: {username}) "
                f"has been permanently deleted by the Main Admin.\n\n"
                f"All account details associated with this account have been removed from our database. "
                f"If you wish to use CraftyKids in the future, you may now re-register a new account "
                f"using your email address ({user_email}) on our registration page:\n"
                f"{website_link}\n\n"
                f"Thank you,\n"
                f"CraftyKids Team"
            )
            send_mail_async(subject, message_body, [user_email])

        log_audit_event(request, 'delete', user, {'source': 'dashboard'}, target_label=username)
        user.delete()
        messages.success(request, f'User {username} permanently deleted!')
        return redirect('/dashboard/#section-archive')
    return render(request, 'main/confirm_delete.html', {'object': user, 'permanent': True})

# Category CRUD

@login_required(login_url='login')
@user_passes_test(is_super_admin, login_url='home')
def category_create(request):
    if request.method == 'POST':
        name = request.POST.get('name', '').strip()
        if name:
            if Category.objects.filter(name=name).exists():
                messages.error(request, 'Category already exists.')
            else:
                category = Category.objects.create(name=name)
                log_audit_event(request, 'create', category, {'source': 'dashboard'})
                messages.success(request, f'Category "{name}" created!')
        return redirect('/dashboard/#section-archive')
    return redirect('/dashboard/#section-archive')

@login_required(login_url='login')
@user_passes_test(is_super_admin, login_url='home')
def category_edit(request, pk):
    category = get_object_or_404(Category, pk=pk)
    if request.method == 'POST':
        name = request.POST.get('name', '').strip()
        if name:
            category.name = name
            category.save()
            log_audit_event(request, 'update', category, {'source': 'dashboard'})
            messages.success(request, f'Category updated to "{name}"!')
    return redirect('dashboard')

@login_required(login_url='login')
@user_passes_test(is_super_admin, login_url='home')
def category_delete(request, pk):
    category = get_object_or_404(Category, pk=pk)
    if request.method == 'POST':
        log_audit_event(request, 'delete', category, {'source': 'dashboard'})
        category.delete()
        messages.success(request, 'Category deleted!')
    return redirect('dashboard')

def explore_subjects(request):
    if not request.user.is_authenticated:
        messages.info(request, "Welcome to CraftyKids! To explore our learning activities and creative projects, please sign in to your account. If you do not have an account yet, please register first to get started.")
        return redirect('login')
    return render(request, 'main/explore_subjects.html')

# Announcements CRUD

def announcement_list(request):
    announcements = Announcement.objects.filter(is_active=True, is_archived=False)
    
    if request.user.is_authenticated and hasattr(request.user, 'profile'):
        profile = request.user.profile
        if profile.role == 'CLIENT':
            from django.db.models import Q
            grade_filter = Q(grade='All Grades')
            if profile.grade_level:
                grade_filter |= Q(grade=profile.grade_level)
            announcements = announcements.filter(target_audience='Student').filter(grade_filter)
    else:
        announcements = announcements.filter(target_audience='Student', grade='All Grades')
        
    announcements = announcements.order_by('-created_at')
    return render(request, 'main/announcement_list.html', {'announcements': announcements})


@login_required(login_url='login')
@user_passes_test(is_super_admin, login_url='home')
def announcement_create(request):
    form = AnnouncementForm(request.POST or None, request.FILES or None)
    if form.is_valid():
        announcement = form.save()
        log_audit_event(request, 'create', announcement, {'source': 'dashboard'})
        Notification.objects.create(
            title="New Announcement",
            message=announcement.title,
            icon="Note",
            link_url=f"/announcements/#announcement-{announcement.id}",
            grade=announcement.grade or 'All Grades',
            target_audience='All'
        )
        messages.success(request, 'Announcement created!')
        return redirect('/dashboard/#section-announcements')
    return render(request, 'main/announcement_form.html', {'form': form, 'title': 'Create Announcement'})


@login_required(login_url='login')
@user_passes_test(is_super_admin, login_url='home')
def announcement_edit(request, pk):
    announcement = get_object_or_404(Announcement, pk=pk)
    form = AnnouncementForm(request.POST or None, request.FILES or None, instance=announcement)
    if form.is_valid():
        announcement = form.save()
        log_audit_event(request, 'update', announcement, {'source': 'dashboard'})
        messages.success(request, 'Announcement updated!')
        return redirect('/dashboard/#section-announcements')
    return render(request, 'main/announcement_form.html', {'form': form, 'title': 'Edit Announcement'})


@login_required(login_url='login')
@user_passes_test(is_super_admin, login_url='home')
def announcement_delete(request, pk):
    announcement = get_object_or_404(Announcement, pk=pk)
    if request.method == 'POST':
        announcement.is_archived = True
        announcement.save()
        log_audit_event(request, 'archive', announcement, {'source': 'dashboard'})
        messages.success(request, 'Announcement archived!')
        return redirect('/dashboard/#section-announcements')
    return render(request, 'main/confirm_delete.html', {'object': announcement})

@login_required(login_url='login')
@user_passes_test(is_super_admin, login_url='home')
def announcement_restore(request, pk):
    announcement = get_object_or_404(Announcement, pk=pk)
    announcement.is_archived = False
    announcement.save()
    log_audit_event(request, 'restore', announcement, {'source': 'dashboard'})
    messages.success(request, 'Announcement restored!')
    return redirect('/dashboard/#section-archive')

@login_required(login_url='login')
@user_passes_test(is_super_admin, login_url='home')
def announcement_permanent_delete(request, pk):
    announcement = get_object_or_404(Announcement, pk=pk)
    if request.method == 'POST':
        log_audit_event(request, 'delete', announcement, {'source': 'dashboard'})
        announcement.delete()
        messages.success(request, 'Announcement permanently deleted!')
        return redirect('/dashboard/#section-archive')
    return render(request, 'main/confirm_delete.html', {'object': announcement, 'permanent': True})

# Calendar Activities

@login_required(login_url='login')
def student_calendar(request):
    import json
    from django.utils.timezone import now
    from datetime import timedelta
    
    # Get all activities for the student
    activities = StudentActivity.objects.filter(user=request.user)
    
    # Generate weekly wrap-up statistics
    today = now().date()
    start_of_week = today - timedelta(days=today.weekday())
    
    week_activities = activities.filter(completed_at__date__gte=start_of_week)
    total_week_crafts = week_activities.count()
    videos_completed = week_activities.filter(video__isnull=False).count()
    flipbooks_completed = week_activities.filter(flipbook__isnull=False).count()
    
    # Prepare data for the frontend calendar
    events = []
    for act in activities:
        title = act.video.title if act.video else act.flipbook.title if act.flipbook else "Activity"
        events.append({
            'title': title,
            'start': act.completed_at.strftime('%Y-%m-%d'),
            'type': 'video' if act.video else 'flipbook'
        })
        
    # Only show school-wide/admin calendar events to students; teacher-created events are strictly private to that teacher
    calendar_events = CalendarEvent.objects.filter(is_archived=False).exclude(author__profile__role='TEACHER')
    for evt in calendar_events:
        events.append({
            'title': evt.title,
            'start': evt.date.strftime('%Y-%m-%d'),
            'type': 'holiday' if evt.event_type == 'Holiday' else 'event',
        })
        
    context = {
        'events_list': events,
        'total_week_crafts': total_week_crafts,
        'videos_completed': videos_completed,
        'flipbooks_completed': flipbooks_completed,
    }
    
    return render(request, 'main/calendar.html', context)

import json
from django.views.decorators.http import require_POST
from django.views.decorators.csrf import csrf_exempt

@login_required
@require_POST
def mark_completed(request):
    try:
        data = json.loads(request.body)
        video_id = data.get('video_id')
        flipbook_id = data.get('flipbook_id')
        
        points_earned = 0
        if video_id:
            video = get_object_or_404(AnimationVideo, pk=video_id)
            activity, created = StudentActivity.objects.get_or_create(user=request.user, video=video)
            if created and hasattr(request.user, 'profile'):
                request.user.profile.points += 50
                request.user.profile.save()
                points_earned = 50
            if hasattr(request.user, 'profile') and request.user.profile.role == 'CLIENT':
                tr, _ = ContentTrackRecord.objects.get_or_create(
                    student=request.user,
                    video=video,
                    defaults={'view_count': 1, 'is_completed': True}
                )
                tr.is_completed = True
                tr.save(update_fields=['is_completed', 'last_viewed_at'])
            return JsonResponse({
                'status': 'success',
                'message': 'Video completion recorded!',
                'points_earned': points_earned,
                'total_points': request.user.profile.points if hasattr(request.user, 'profile') else 0
            })
            
        if flipbook_id:
            flipbook = get_object_or_404(Flipbook, pk=flipbook_id)
            activity, created = StudentActivity.objects.get_or_create(user=request.user, flipbook=flipbook)
            if created and hasattr(request.user, 'profile'):
                request.user.profile.points += 50
                request.user.profile.save()
                points_earned = 50
            if hasattr(request.user, 'profile') and request.user.profile.role == 'CLIENT':
                tr, _ = ContentTrackRecord.objects.get_or_create(
                    student=request.user,
                    flipbook=flipbook,
                    defaults={'view_count': 1, 'is_completed': True}
                )
                tr.is_completed = True
                tr.save(update_fields=['is_completed', 'last_viewed_at'])
            return JsonResponse({
                'status': 'success',
                'message': 'Flipbook completion recorded!',
                'points_earned': points_earned,
                'total_points': request.user.profile.points if hasattr(request.user, 'profile') else 0
            })
            
        return JsonResponse({'status': 'error', 'message': 'No valid ID provided.'}, status=400)
    except Exception as e:
        return JsonResponse({'status': 'error', 'message': str(e)}, status=500)

# Calendar Events CRUD

def _can_manage_calendar_event(user, event):
    """Teachers can only view/manage their own calendar events; admins only manage non-teacher events."""
    is_teacher_author = bool(
        event.author and hasattr(event.author, 'profile') and event.author.profile.role == 'TEACHER'
    )
    if is_super_admin(user):
        return not is_teacher_author
    return event.author_id == user.id


@login_required(login_url='login')
@user_passes_test(is_staff_or_teacher, login_url='home')
def calendar_event_create(request):
    form = CalendarEventForm(request.POST or None, request.FILES or None)
    if form.is_valid():
        event = form.save(commit=False)
        event.author = request.user
        event.save()
        log_audit_event(request, 'create', event, {'source': 'dashboard', 'status': 'approved'})
        messages.success(request, 'Calendar Event/Holiday added successfully!')
        return redirect('/dashboard/#section-calendar')
    return render(request, 'main/calendar_event_form.html', {'form': form, 'title': 'Add Calendar Event'})

@login_required(login_url='login')
@user_passes_test(is_staff_or_teacher, login_url='home')
def calendar_event_edit(request, pk):
    event = get_object_or_404(CalendarEvent, pk=pk)
    if not _can_manage_calendar_event(request.user, event):
        messages.error(request, 'You do not have permission to edit this calendar event.')
        return redirect('/dashboard/#section-calendar')
    form = CalendarEventForm(request.POST or None, request.FILES or None, instance=event)
    if form.is_valid():
        updated_event = form.save()
        log_audit_event(request, 'update', updated_event, {'source': 'dashboard'})
        messages.success(request, 'Calendar Event/Holiday updated successfully!')
        return redirect('/dashboard/#section-calendar')
    return render(request, 'main/calendar_event_form.html', {'form': form, 'title': 'Edit Calendar Event'})

@login_required(login_url='login')
@user_passes_test(is_staff_or_teacher, login_url='home')
def calendar_event_delete(request, pk):
    event = get_object_or_404(CalendarEvent, pk=pk)
    if not _can_manage_calendar_event(request.user, event):
        messages.error(request, 'You do not have permission to archive this calendar event.')
        return redirect('/dashboard/#section-calendar')
    if request.method == 'POST':
        event.is_archived = True
        event.save()
        log_audit_event(request, 'archive', event, {'source': 'dashboard'})
        messages.success(request, 'Calendar Event/Holiday archived successfully!')
        return redirect('/dashboard/#section-calendar')
    return render(request, 'main/confirm_delete.html', {'object': event})

@login_required(login_url='login')
@user_passes_test(is_staff_or_teacher, login_url='home')
def calendar_event_restore(request, pk):
    event = get_object_or_404(CalendarEvent, pk=pk)
    if not _can_manage_calendar_event(request.user, event):
        messages.error(request, 'You do not have permission to restore this calendar event.')
        return redirect('/dashboard/#section-archive')
    event.is_archived = False
    event.save()
    log_audit_event(request, 'restore', event, {'source': 'dashboard'})
    messages.success(request, 'Calendar Event restored successfully!')
    return redirect('/dashboard/#section-archive')

@login_required(login_url='login')
@user_passes_test(is_staff_or_teacher, login_url='home')
def calendar_event_permanent_delete(request, pk):
    event = get_object_or_404(CalendarEvent, pk=pk)
    if not _can_manage_calendar_event(request.user, event):
        messages.error(request, 'You do not have permission to delete this calendar event.')
        return redirect('/dashboard/#section-archive')
    if request.method == 'POST':
        log_audit_event(request, 'delete', event, {'source': 'dashboard'})
        event.delete()
        messages.success(request, 'Calendar Event permanently deleted!')
        return redirect('/dashboard/#section-archive')
    return render(request, 'main/confirm_delete.html', {'object': event, 'permanent': True})

@login_required(login_url='login')
def bulk_archive_action(request):
    if request.method != 'POST':
        return JsonResponse({'status': 'error', 'message': 'Only POST is allowed'}, status=400)
    
    try:
        data = json.loads(request.body)
        action = data.get('action')
        model_type = data.get('model_type')
        ids = data.get('ids', [])
    except Exception as e:
        return JsonResponse({'status': 'error', 'message': f'Invalid request data: {str(e)}'}, status=400)
    
    if not action or not model_type or not ids:
        return JsonResponse({'status': 'error', 'message': 'Missing action, model_type, or ids'}, status=400)
        
    if action not in ['restore', 'delete']:
        return JsonResponse({'status': 'error', 'message': 'Invalid action'}, status=400)
        
    is_admin = is_super_admin(request.user)
    is_staff_teacher = is_staff_or_teacher(request.user)
    
    if not is_staff_teacher and not is_admin:
        return JsonResponse({'status': 'error', 'message': 'Permission denied'}, status=403)
        
    count = 0
    errors = []
    
    for pk in ids:
        try:
            if model_type == 'video':
                video = get_object_or_404(AnimationVideo, pk=pk)
                if not is_admin and video.author != request.user:
                    errors.append(f"Permission denied for Video ID {pk}")
                    continue
                if action == 'restore':
                    video.is_archived = False
                    video.save()
                    log_audit_event(request, 'restore', video, {'source': 'dashboard', 'bulk': True})
                elif action == 'delete':
                    log_audit_event(request, 'delete', video, {'source': 'dashboard', 'bulk': True})
                    video.delete()
                    
            elif model_type == 'flipbook':
                flipbook = get_object_or_404(Flipbook, pk=pk)
                if not is_admin and flipbook.author != request.user:
                    errors.append(f"Permission denied for Flipbook ID {pk}")
                    continue
                if action == 'restore':
                    flipbook.is_archived = False
                    flipbook.save()
                    log_audit_event(request, 'restore', flipbook, {'source': 'dashboard', 'bulk': True})
                elif action == 'delete':
                    log_audit_event(request, 'delete', flipbook, {'source': 'dashboard', 'bulk': True})
                    flipbook.delete()
                    
            elif model_type == 'announcement':
                if not is_admin:
                    errors.append(f"Permission denied for Announcement ID {pk}")
                    continue
                announcement = get_object_or_404(Announcement, pk=pk)
                if action == 'restore':
                    announcement.is_archived = False
                    announcement.save()
                    log_audit_event(request, 'restore', announcement, {'source': 'dashboard', 'bulk': True})
                elif action == 'delete':
                    log_audit_event(request, 'delete', announcement, {'source': 'dashboard', 'bulk': True})
                    announcement.delete()
                    
            elif model_type == 'user':
                if not is_admin:
                    errors.append(f"Permission denied for User ID {pk}")
                    continue
                if request.user.pk == pk and action == 'delete':
                    errors.append("You cannot delete your own account")
                    continue
                user = get_object_or_404(User, pk=pk)
                if action == 'restore':
                    if hasattr(user, 'profile'):
                        user.profile.is_archived = False
                        user.profile.save()
                    user.is_active = True
                    user.save()
                    log_audit_event(request, 'restore', user, {'source': 'dashboard', 'bulk': True}, target_label=user.username)
                elif action == 'delete':
                    user_email = user.email
                    display_name = f"{user.first_name} {user.last_name}".strip() or user.username
                    if user_email:
                        subject = "Account Deletion Notice - CraftyKids"
                        website_link = request.build_absolute_uri('/')
                        message_body = (
                            f"Hello {display_name},\n\n"
                            f"This email is to inform you that your CraftyKids account (username: {user.username}) "
                            f"has been permanently deleted by the Main Admin.\n\n"
                            f"All account details associated with this account have been removed from our database. "
                            f"If you wish to use CraftyKids in the future, you may now re-register a new account "
                            f"using your email address ({user_email}) on our registration page:\n"
                            f"{website_link}\n\n"
                            f"Thank you,\n"
                            f"CraftyKids Team"
                        )
                        send_mail_async(subject, message_body, [user_email])
                    log_audit_event(request, 'delete', user, {'source': 'dashboard', 'bulk': True}, target_label=user.username)
                    user.delete()
                    
            elif model_type in ('calendar', 'event'):
                if not is_staff_teacher and not is_admin:
                    errors.append(f"Permission denied for Calendar Event ID {pk}")
                    continue
                event = get_object_or_404(CalendarEvent, pk=pk)
                if not _can_manage_calendar_event(request.user, event):
                    errors.append(f"Permission denied for Calendar Event ID {pk}")
                    continue
                if action == 'restore':
                    event.is_archived = False
                    event.save()
                    log_audit_event(request, 'restore', event, {'source': 'dashboard', 'bulk': True})
                elif action == 'delete':
                    log_audit_event(request, 'delete', event, {'source': 'dashboard', 'bulk': True})
                    event.delete()
            elif model_type == 'mini_activity':
                if not is_staff_teacher and not is_admin:
                    errors.append(f"Permission denied for Mini Activity ID {pk}")
                    continue
                act = get_object_or_404(MiniActivity, pk=pk)
                if not is_admin and act.teacher != request.user:
                    errors.append(f"Permission denied for Mini Activity ID {pk}")
                    continue
                if action == 'restore':
                    act.is_archived = False
                    act.save()
                    log_audit_event(request, 'restore', act, {'source': 'dashboard', 'bulk': True})
                elif action == 'delete':
                    log_audit_event(request, 'delete', act, {'source': 'dashboard', 'bulk': True})
                    act.delete()
            else:
                return JsonResponse({'status': 'error', 'message': f'Unknown model type: {model_type}'}, status=400)
                
            count += 1
        except Exception as ex:
            errors.append(f"Error processing {model_type} ID {pk}: {str(ex)}")
            
    if errors and count == 0:
        return JsonResponse({'status': 'error', 'message': "; ".join(errors)}, status=400)
    
    action_label = "restored" if action == 'restore' else "permanently deleted"
    msg = f"Successfully {action_label} {count} item(s)."
    if errors:
        msg += " Warnings: " + "; ".join(errors)
    return JsonResponse({'status': 'success', 'message': msg})

@login_required(login_url='login')
@user_passes_test(is_super_admin, login_url='home')
def bulk_approval_action(request):
    if request.method != 'POST':
        return JsonResponse({'status': 'error', 'message': 'Only POST is allowed'}, status=400)
    
    try:
        data = json.loads(request.body)
        action = data.get('action')
        model_type = data.get('model_type')
        ids = data.get('ids', [])
    except Exception as e:
        return JsonResponse({'status': 'error', 'message': f'Invalid request data: {str(e)}'}, status=400)
    
    if not action or not model_type or not ids:
        return JsonResponse({'status': 'error', 'message': 'Missing action, model_type, or ids'}, status=400)
        
    if action not in ['approve', 'deny']:
        return JsonResponse({'status': 'error', 'message': 'Invalid action'}, status=400)
        
    count = 0
    errors = []
    
    for pk in ids:
        try:
            if model_type == 'user':
                user = get_object_or_404(User, pk=pk)
                role_display = user.profile.get_role_display() if hasattr(user, 'profile') else 'User'
                if action == 'approve':
                    if hasattr(user, 'profile'):
                        user.profile.is_approved = True
                        user.profile.save()
                    if hasattr(user, 'profile') and user.profile.role == 'TEACHER':
                        user.is_staff = True
                    user.save()
                    
                    if user.email:
                        subject = "Account Approved - CraftyKids"
                        login_link = request.build_absolute_uri(reverse('login'))
                        message_body = (
                            f"Hello {user.first_name or user.username},\n\n"
                            f"Great news! Your account on CraftyKids has been approved by the Main Admin.\n\n"
                            f"You can now log in to your account and explore all our features:\n"
                            f"{login_link}\n\n"
                            f"Thank you,\n"
                            f"CraftyKids Team"
                        )
                        login_link = request.build_absolute_uri(reverse('login'))
                        from main.email_utils import get_email_template
                        t_body, h_body = get_email_template(
                            title="Your Account Has Been Approved",
                            greeting_name=user.first_name or user.username,
                            body_paragraphs=[
                                "Great news! Your account on Crafty Kids has been officially approved by the Main Admin.",
                                "You can now log in to access all interactive lessons, quizzes, and learning materials."
                            ],
                            detail_rows=[
                                ("Username", user.username),
                                ("Email", user.email),
                                ("Status", "Active & Approved")
                            ],
                            button_text="Log In to Crafty Kids",
                            button_url=login_link
                        )
                        send_mail_async(subject, t_body, [user.email], html_message=h_body)
                    
                    log_audit_event(request, 'approve', user, {'source': 'dashboard', 'bulk': True}, target_label=user.username)
                    
                elif action == 'deny':
                    username = user.username
                    if user.email:
                        subject = "Registration Status Update - CraftyKids"
                        website_link = request.build_absolute_uri('/')
                        full_name = f"{user.first_name} {user.last_name}".strip() or username
                        message_body = (
                            f"Hello {full_name},\n\n"
                            f"We are writing to notify you that your registration request for CraftyKids ({username}) "
                            f"was reviewed and has been declined by the Main Admin at this time.\n\n"
                            f"Your registration details have been deactivated. If you wish to re-apply or create a new account, "
                            f"you are welcome to submit a new registration using your email address ({user.email}) here:\n"
                            f"{website_link}\n\n"
                            f"Thank you,\n"
                            f"CraftyKids Team"
                        )
                        send_mail_async(subject, message_body, [user.email])
                    if hasattr(user, 'profile'):
                        user.profile.is_archived = True
                        user.profile.save()
                    user.is_active = False
                    user.save()
                    log_audit_event(request, 'archive', user, {'source': 'dashboard', 'bulk': True}, target_label=username)
                    
            elif model_type == 'video':
                video = get_object_or_404(AnimationVideo, pk=pk)
                if action == 'approve':
                    AnimationVideo.objects.filter(pk=pk).update(is_approved=True)
                    notify_content_published(video, 'video')
                    log_audit_event(request, 'approve', video, {'source': 'dashboard', 'bulk': True})
                elif action == 'deny':
                    log_audit_event(request, 'delete', video, {'source': 'dashboard', 'bulk': True})
                    video.delete()
                    
            elif model_type == 'flipbook':
                flipbook = get_object_or_404(Flipbook, pk=pk)
                if action == 'approve':
                    Flipbook.objects.filter(pk=pk).update(is_approved=True)
                    notify_content_published(flipbook, 'flipbook')
                    log_audit_event(request, 'approve', flipbook, {'source': 'dashboard', 'bulk': True})
                elif action == 'deny':
                    log_audit_event(request, 'delete', flipbook, {'source': 'dashboard', 'bulk': True})
                    flipbook.delete()
            else:
                errors.append(f"Unknown model type: {model_type}")
                continue
                
            count += 1
        except Exception as ex:
            errors.append(f"Error processing {model_type} ID {pk}: {str(ex)}")
            
    if errors and count == 0:
        return JsonResponse({'status': 'error', 'message': "; ".join(errors)}, status=400)
        
    action_label = "approved" if action == 'approve' else "denied"
    msg = f"Successfully {action_label} {count} item(s)."
    if errors:
        msg += " Warnings: " + "; ".join(errors)
    return JsonResponse({'status': 'success', 'message': msg})

@login_required(login_url='login')
@user_passes_test(is_super_admin, login_url='home')
def bulk_archive_announcements(request):
    if request.method != 'POST':
        return JsonResponse({'status': 'error', 'message': 'Only POST is allowed'}, status=400)
    
    try:
        data = json.loads(request.body)
        ids = data.get('ids', [])
    except Exception as e:
        return JsonResponse({'status': 'error', 'message': f'Invalid request data: {str(e)}'}, status=400)
    
    if not ids:
        return JsonResponse({'status': 'error', 'message': 'No announcements selected'}, status=400)
        
    count = 0
    for pk in ids:
        try:
            announcement = get_object_or_404(Announcement, pk=pk)
            announcement.is_archived = True
            announcement.save()
            log_audit_event(request, 'archive', announcement, {'source': 'dashboard', 'bulk': True})
            count += 1
        except Exception:
            pass
            
    return JsonResponse({'status': 'success', 'message': f'Successfully archived {count} announcement(s).'})

@login_required(login_url='login')
@user_passes_test(is_super_admin, login_url='home')
@require_POST
def mark_pending_viewed(request):
    try:
        data = json.loads(request.body.decode('utf-8'))
    except Exception:
        data = request.POST

    item_type = data.get('type')  # 'user', 'video', 'flipbook'
    raw_ids = data.get('ids', [])
    if isinstance(raw_ids, str):
        raw_ids = [i.strip() for i in raw_ids.split(',') if i.strip()]
    elif isinstance(raw_ids, int):
        raw_ids = [raw_ids]

    clean_ids = []
    for x in raw_ids:
        try:
            clean_ids.append(int(x))
        except (ValueError, TypeError):
            pass

    if item_type == 'user':
        viewed = set(request.session.get('viewed_pending_user_ids', []))
        viewed.update(clean_ids)
        request.session['viewed_pending_user_ids'] = list(viewed)
        request.session.modified = True
    elif item_type == 'video':
        viewed = set(request.session.get('viewed_pending_video_ids', []))
        viewed.update(clean_ids)
        request.session['viewed_pending_video_ids'] = list(viewed)
        request.session.modified = True
    elif item_type == 'flipbook':
        viewed = set(request.session.get('viewed_pending_flipbook_ids', []))
        viewed.update(clean_ids)
        request.session['viewed_pending_flipbook_ids'] = list(viewed)
        request.session.modified = True

    return JsonResponse({'status': 'success', 'viewed_count': len(clean_ids)})

# Teacher Tasks API
from django.views.decorators.http import require_POST
from datetime import datetime

@login_required(login_url='login')
@require_POST
def task_create_api(request):
    try:
        data = json.loads(request.body)
        title = data.get('title', '').strip()
        if not title:
            return JsonResponse({'status': 'error', 'message': 'Title is required'}, status=400)
            
        task = TeacherTask.objects.create(
            user=request.user,
            title=title,
            status='To Do'
        )
        return JsonResponse({
            'status': 'success',
            'task': {
                'id': task.id,
                'title': task.title,
                'status': task.status,
                'due_date': task.due_date.strftime('%Y-%m-%d') if task.due_date else None,
            }
        })
    except Exception as e:
        return JsonResponse({'status': 'error', 'message': str(e)}, status=500)

@login_required(login_url='login')
@require_POST
def task_update_api(request, task_id):
    try:
        task = get_object_or_404(TeacherTask, id=task_id, user=request.user)
        data = json.loads(request.body)
        
        if 'title' in data:
            task.title = data['title'].strip()
        if 'status' in data:
            task.status = data['status']
        if 'due_date' in data:
            due_date_str = data['due_date']
            if due_date_str:
                task.due_date = datetime.strptime(due_date_str, '%Y-%m-%d').date()
            else:
                task.due_date = None
                
        task.save()
        return JsonResponse({
            'status': 'success',
            'task': {
                'id': task.id,
                'title': task.title,
                'status': task.status,
                'due_date': task.due_date.strftime('%Y-%m-%d') if task.due_date else None,
            }
        })
    except Exception as e:
        return JsonResponse({'status': 'error', 'message': str(e)}, status=500)

@login_required(login_url='login')
@require_POST
def task_delete_api(request, task_id):
    try:
        task = get_object_or_404(TeacherTask, id=task_id, user=request.user)
        task.delete()
        return JsonResponse({'status': 'success'})
    except Exception as e:
        return JsonResponse({'status': 'error', 'message': str(e)}, status=500)

@require_POST
def increment_announcement_views(request, pk):
    try:
        announcement = get_object_or_404(Announcement, pk=pk)
        announcement.views += 1
        announcement.save(update_fields=['views'])
        return JsonResponse({'status': 'success', 'views': announcement.views})
    except Exception as e:
        return JsonResponse({'status': 'error', 'message': str(e)}, status=500)

import random
from django.core.mail import send_mail
from django.utils import timezone
from datetime import timedelta

def forgot_password_view(request):
    if request.method == 'POST':
        email = request.POST.get('email')
        if not email:
            messages.error(request, "Please enter your email address.")
            return redirect('forgot_password')
        
        user = User.objects.filter(email=email).first()
        if user:
            code = str(random.randint(100000, 999999))
            PasswordResetCode.objects.filter(user=user).delete()
            PasswordResetCode.objects.create(user=user, code=code)
            
            subject = "Your Password Reset Code - Crafty Kids"
            from main.email_utils import get_email_template
            text_body, html_body = get_email_template(
                title="Password Reset Verification Code",
                greeting_name=user.first_name or user.username,
                body_paragraphs=[
                    "We received a request to reset the password for your Crafty Kids account.",
                    f"Your 6-digit password reset verification code is: <strong style='font-size: 22px; color: #16a34a; letter-spacing: 2px;'>{code}</strong>",
                    "This code will expire in 15 minutes. If you did not request a password reset, please ignore this email or contact an administrator."
                ],
                detail_rows=[
                    ("Reset Code", code),
                    ("Valid For", "15 minutes")
                ]
            )
            send_mail_async(subject, text_body, [email], html_message=html_body)
            request.session['reset_email'] = email
            messages.success(request, "A 6-digit password reset code has been sent to your email.")
            return redirect('verify_reset_code')
        else:
            messages.error(request, "No account found with that email address.")
            return redirect('forgot_password')

    return render(request, 'main/forgot_password.html')

def verify_reset_code_view(request):
    email = request.session.get('reset_email')
    if not email:
        messages.error(request, "Session expired. Please request a new code.")
        return redirect('forgot_password')

    if request.method == 'POST':
        code = request.POST.get('code')
        user = User.objects.filter(email=email).first()
        if user:
            reset_obj = PasswordResetCode.objects.filter(user=user).first()
            if reset_obj and reset_obj.code == code:
                if timezone.now() > reset_obj.created_at + timedelta(minutes=15):
                    messages.error(request, "This code has expired. Please request a new one.")
                    reset_obj.delete()
                    return redirect('forgot_password')
                
                request.session['reset_verified'] = True
                reset_obj.delete()
                messages.success(request, "Code verified! Please enter your new password.")
                return redirect('reset_password')
            else:
                messages.error(request, "Invalid code. Please try again.")
        else:
            messages.error(request, "User not found.")
            return redirect('forgot_password')

    return render(request, 'main/verify_reset_code.html', {'email': email})

def reset_password_view(request):
    if not request.session.get('reset_verified'):
        messages.error(request, "Please verify your reset code first.")
        return redirect('forgot_password')

    if request.method == 'POST':
        new_password = request.POST.get('new_password')
        confirm_password = request.POST.get('confirm_password')

        if len(new_password) < 8:
            messages.error(request, "Password must be at least 8 characters long.")
            return redirect('reset_password')
        
        if new_password != confirm_password:
            messages.error(request, "Passwords do not match.")
            return redirect('reset_password')

        email = request.session.get('reset_email')
        user = User.objects.filter(email=email).first()
        if user:
            user.set_password(new_password)
            user.save()
            del request.session['reset_email']
            del request.session['reset_verified']
            messages.success(request, "Your password has been reset successfully. You can now log in.")
            return redirect('login')
        else:
            messages.error(request, "An error occurred. Please try again.")
            return redirect('forgot_password')

    return render(request, 'main/reset_password.html')


@login_required(login_url='login')
@user_passes_test(is_staff_or_teacher, login_url='home')
def quiz_manage(request, pk):
    flipbook = get_object_or_404(Flipbook, pk=pk)
    quiz, created = FlipbookQuiz.objects.get_or_create(flipbook=flipbook)
    
    quiz_form = FlipbookQuizForm(request.POST or None, instance=quiz, prefix='quiz')
    question_form = FlipbookQuestionForm(request.POST or None, prefix='question')
    
    if request.method == 'POST':
        if 'update_quiz' in request.POST:
            if quiz_form.is_valid():
                quiz_form.save()
                messages.success(request, 'Quiz settings updated successfully!')
                return redirect('quiz_manage', pk=pk)
        else:
            if question_form.is_valid():
                q = question_form.save(commit=False)
                q.quiz = quiz
                q.save()
                messages.success(request, 'Question added successfully!')
                return redirect('quiz_manage', pk=pk)

    questions = quiz.questions.all()
    context = {
        'flipbook': flipbook,
        'quiz': quiz,
        'quiz_form': quiz_form,
        'question_form': question_form,
        'questions': questions,
    }
    return render(request, 'main/quiz_manage.html', context)


@login_required(login_url='login')
@user_passes_test(is_staff_or_teacher, login_url='home')
def quiz_question_delete(request, pk):
    question = get_object_or_404(FlipbookQuestion, pk=pk)
    flipbook_pk = question.quiz.flipbook.pk
    if request.method == 'POST':
        question.delete()
        messages.success(request, 'Question deleted successfully!')
    return redirect('quiz_manage', pk=flipbook_pk)


@login_required
@require_POST
def submit_flipbook_quiz(request):
    try:
        data = json.loads(request.body)
        flipbook_id = data.get('flipbook_id')
        quiz_id = data.get('quiz_id')
        answers = data.get('answers', {})

        if quiz_id:
            quiz = get_object_or_404(FlipbookQuiz, pk=quiz_id)
        elif flipbook_id:
            quiz = get_object_or_404(FlipbookQuiz, flipbook_id=flipbook_id)
        else:
            return JsonResponse({'status': 'error', 'message': 'Quiz or Flipbook ID required.'}, status=400)

        questions = quiz.questions.all()
        total_questions = questions.count()
        if total_questions == 0:
            return JsonResponse({'status': 'error', 'message': 'This assessment has no questions.'}, status=400)

        score = 0
        for q in questions:
            user_ans = answers.get(str(q.pk)) or answers.get(q.pk)
            if user_ans and str(user_ans).upper() == q.correct_option.upper():
                score += 1

        pct = int((score / total_questions) * 100)
        passed = pct >= quiz.pass_percentage

        existing_attempt = StudentQuizAttempt.objects.filter(user=request.user, quiz=quiz, passed=True).exists()

        attempt = StudentQuizAttempt.objects.create(
            user=request.user,
            quiz=quiz,
            score=score,
            total_questions=total_questions,
            passed=passed
        )

        stars_awarded = 0
        if passed and not existing_attempt:
            stars_awarded = 30
            if hasattr(request.user, 'profile'):
                request.user.profile.points += stars_awarded
                request.user.profile.save()

        return JsonResponse({
            'status': 'success',
            'score': score,
            'total': total_questions,
            'percentage': pct,
            'passed': passed,
            'pass_percentage': quiz.pass_percentage,
            'stars_awarded': stars_awarded,
            'total_points': request.user.profile.points if hasattr(request.user, 'profile') else 0
        })
    except Exception as e:
        return JsonResponse({'status': 'error', 'message': str(e)}, status=500)



import mimetypes

def flipbook_pdf_proxy(request, pk):
    if request.method == 'OPTIONS':
        resp = HttpResponse()
        resp['Access-Control-Allow-Origin'] = '*'
        resp['Access-Control-Allow-Methods'] = 'GET, HEAD, OPTIONS'
        resp['Access-Control-Allow-Headers'] = '*'
        return resp

    flipbook = get_object_or_404(Flipbook, pk=pk)
    if not flipbook.pdf_file:
        raise Http404("No PDF file found for this flipbook.")

    filename = os.path.basename(flipbook.pdf_file.name)
    pdf_url = flipbook.pdf_file.url

    # 1. If it's a full remote URL (S3, Cloudinary, etc.)
    if pdf_url.startswith('http://') or pdf_url.startswith('https://'):
        try:
            safe_url = urllib.parse.quote(pdf_url, safe=':/?#[]@!$&\'()*+,;=')
            req = urllib.request.Request(safe_url, headers={'User-Agent': 'CraftyKids/1.0'})
            remote_resp = urllib.request.urlopen(req, timeout=25)
            data = remote_resp.read()
            response = HttpResponse(data, content_type='application/pdf')
            response['Access-Control-Allow-Origin'] = '*'
            response['Access-Control-Allow-Methods'] = 'GET, HEAD, OPTIONS'
            response['Access-Control-Allow-Headers'] = '*'
            response['Cache-Control'] = 'public, max-age=86400'
            response['Content-Disposition'] = f'inline; filename="{filename}"'
            return response
        except Exception as e:
            return HttpResponse(f"Error fetching PDF: {e}", status=502)

    # 2. Try media_proxy with multiple candidate paths (checks local MEDIA_ROOT, alternative folders, and Cloudflare R2)
    candidates = [
        flipbook.pdf_file.name.lstrip('/'),
        f"flipbook_pdfs/{filename}",
        f"flipbooks/{filename}",
        filename,
    ]
    for cand in candidates:
        try:
            resp = media_proxy(request, cand)
            if resp.status_code == 200:
                resp['Content-Type'] = 'application/pdf'
                resp['Content-Disposition'] = f'inline; filename="{filename}"'
                resp['Access-Control-Allow-Origin'] = '*'
                resp['Access-Control-Allow-Methods'] = 'GET, HEAD, OPTIONS'
                resp['Access-Control-Allow-Headers'] = '*'
                return resp
        except Exception:
            pass

    # 3. Direct local file check fallback
    try:
        file_path = flipbook.pdf_file.path
        if file_path and os.path.exists(file_path):
            from django.http import FileResponse
            resp = FileResponse(open(file_path, 'rb'), content_type='application/pdf')
            resp['Access-Control-Allow-Origin'] = '*'
            resp['Access-Control-Allow-Methods'] = 'GET, HEAD, OPTIONS'
            resp['Access-Control-Allow-Headers'] = '*'
            resp['Content-Disposition'] = f'inline; filename="{filename}"'
            return resp
    except Exception:
        pass

    raise Http404(f"PDF file '{filename}' could not be located on disk or cloud storage.")

def media_proxy(request, filepath):
    if request.method == 'OPTIONS':
        resp = HttpResponse()
        resp['Access-Control-Allow-Origin'] = '*'
        resp['Access-Control-Allow-Methods'] = 'GET, HEAD, OPTIONS'
        resp['Access-Control-Allow-Headers'] = '*'
        return resp

    # 1. Check if the file exists on the local filesystem (uploaded content)
    local_path = os.path.join(settings.MEDIA_ROOT, filepath)
    if os.path.exists(local_path) and os.path.isfile(local_path):
        content_type, _ = mimetypes.guess_type(local_path)
        from django.http import FileResponse
        response = FileResponse(open(local_path, 'rb'), content_type=content_type or 'application/octet-stream')
        response['Access-Control-Allow-Origin'] = '*'
        response['Access-Control-Allow-Methods'] = 'GET, HEAD, OPTIONS'
        response['Access-Control-Allow-Headers'] = '*'
        response['Cache-Control'] = 'public, max-age=86400'
        return response

    # 1b. Check alternative local folders for the filename
    filename = os.path.basename(filepath)
    alt_local_dirs = ['flipbook_pdfs', 'flipbooks', 'announcements', 'thumbnails', 'events', 'avatars', '']
    for folder in alt_local_dirs:
        alt_path = os.path.join(settings.MEDIA_ROOT, folder, filename) if folder else os.path.join(settings.MEDIA_ROOT, filename)
        if os.path.exists(alt_path) and os.path.isfile(alt_path):
            content_type, _ = mimetypes.guess_type(alt_path)
            from django.http import FileResponse
            response = FileResponse(open(alt_path, 'rb'), content_type=content_type or 'application/octet-stream')
            response['Access-Control-Allow-Origin'] = '*'
            response['Access-Control-Allow-Methods'] = 'GET, HEAD, OPTIONS'
            response['Access-Control-Allow-Headers'] = '*'
            response['Cache-Control'] = 'public, max-age=86400'
            return response

    # 2. Fallback to Cloudflare R2 for seed data and pre-uploaded assets
    base_r2 = getattr(settings, 'CLOUDFLARE_R2_URL', 'https://pub-f88888ca49534716892f76459482d932.r2.dev/').rstrip('/')
    
    r2_candidates = [filepath.lstrip('/')]
    if filepath.startswith('announcements/'):
        r2_candidates.extend([
            f"flipbooks/{filename}",
            f"thumbnails/{filename}",
            f"events/{filename}",
            filename
        ])
    if 'flipbook' in filepath.lower() or filename.lower().endswith('.pdf'):
        r2_candidates.extend([
            f"flipbook_pdfs/{filename}",
            f"flipbooks/{filename}",
            filename
        ])

    for cand in r2_candidates:
        target_url = f"{base_r2}/{cand}"
        content_type, _ = mimetypes.guess_type(cand)
        if not content_type:
            content_type = 'application/octet-stream'

        try:
            req = urllib.request.Request(target_url, headers={'User-Agent': 'CraftyKids/1.0'})
            remote_resp = urllib.request.urlopen(req, timeout=15)
            data = remote_resp.read()
            response = HttpResponse(data, content_type=content_type)
            response['Access-Control-Allow-Origin'] = '*'
            response['Access-Control-Allow-Methods'] = 'GET, HEAD, OPTIONS'
            response['Access-Control-Allow-Headers'] = '*'
            response['Cache-Control'] = 'public, max-age=86400'
            return response
        except Exception:
            continue

    return HttpResponse("File not found", status=404)


# ====================================================
# STUDENT ROSTER (ADMIN & REGISTRATION)
# ====================================================

@login_required(login_url='login')
@user_passes_test(is_super_admin, login_url='home')
def student_roster_create(request):
    if request.method == 'POST':
        raw_lrn = request.POST.get('lrn_number', '')
        lrn_number = re.sub(r'\D', '', raw_lrn) if raw_lrn else ''
        first_name = request.POST.get('first_name', '').strip()
        middle_name = request.POST.get('middle_name', '').strip()
        last_name = request.POST.get('last_name', '').strip()
        suffix = request.POST.get('suffix', '').strip()
        grade_level = request.POST.get('grade_level', '').strip()
        section = request.POST.get('section', '').strip()

        if not lrn_number or len(lrn_number) != 12:
            messages.error(request, "LRN must be exactly 12 numeric digits.")
            return redirect('/dashboard/#section-roster')

        if ValidStudent.objects.filter(lrn_number=lrn_number).exists():
            messages.error(request, f"A student with LRN {lrn_number} already exists in the roster.")
            return redirect('/dashboard/#section-roster')

        if not first_name or not last_name:
            messages.error(request, "First Name and Last Name are required.")
            return redirect('/dashboard/#section-roster')

        if not grade_level or not section:
            messages.error(request, "Grade Level and Section are required.")
            return redirect('/dashboard/#section-roster')

        student = ValidStudent.objects.create(
            lrn_number=lrn_number,
            first_name=first_name,
            middle_name=middle_name or None,
            last_name=last_name,
            suffix=suffix or None,
            grade_level=grade_level,
            section=section,
            is_registered=False
        )

        log_audit_event(
            request,
            'create',
            student,
            {'lrn': lrn_number, 'name': student.full_name, 'grade': grade_level, 'section': section},
            target_label=f"Student Roster: {lrn_number}"
        )

        messages.success(request, f"Student {student.full_name} (LRN: {student.lrn_number}) was added to the Student Roster.")
        return redirect('/dashboard/#section-roster')

    return redirect('/dashboard/#section-roster')


@login_required(login_url='login')
@user_passes_test(is_super_admin, login_url='home')
def student_roster_edit(request, pk):
    student = get_object_or_404(ValidStudent, pk=pk)

    if request.method == 'POST':
        raw_lrn = request.POST.get('lrn_number', '')
        lrn_number = re.sub(r'\D', '', raw_lrn) if raw_lrn else ''
        first_name = request.POST.get('first_name', '').strip()
        middle_name = request.POST.get('middle_name', '').strip()
        last_name = request.POST.get('last_name', '').strip()
        suffix = request.POST.get('suffix', '').strip()
        grade_level = request.POST.get('grade_level', '').strip()
        section = request.POST.get('section', '').strip()

        if not lrn_number or len(lrn_number) != 12:
            messages.error(request, "LRN must be exactly 12 numeric digits.")
            return redirect('/dashboard/#section-roster')

        if ValidStudent.objects.filter(lrn_number=lrn_number).exclude(pk=pk).exists():
            messages.error(request, f"Another student with LRN {lrn_number} already exists.")
            return redirect('/dashboard/#section-roster')

        if not first_name or not last_name:
            messages.error(request, "First Name and Last Name are required.")
            return redirect('/dashboard/#section-roster')

        if not grade_level or not section:
            messages.error(request, "Grade Level and Section are required.")
            return redirect('/dashboard/#section-roster')

        student.lrn_number = lrn_number
        student.first_name = first_name
        student.middle_name = middle_name or None
        student.last_name = last_name
        student.suffix = suffix or None
        student.grade_level = grade_level
        student.section = section
        student.save()

        log_audit_event(
            request,
            'update',
            student,
            {'lrn': lrn_number, 'name': student.full_name},
            target_label=f"Student Roster: {lrn_number}"
        )

        messages.success(request, f"Student {student.full_name} was updated successfully.")
        return redirect('/dashboard/#section-roster')

    return redirect('/dashboard/#section-roster')


@login_required(login_url='login')
@user_passes_test(is_super_admin, login_url='home')
def student_roster_delete(request, pk):
    student = get_object_or_404(ValidStudent, pk=pk)

    if request.method == 'POST':
        full_name = student.full_name
        lrn = student.lrn_number
        log_audit_event(
            request,
            'delete',
            student,
            {'lrn': lrn, 'name': full_name},
            target_label=f"Student Roster: {lrn}"
        )
        student.delete()
        messages.success(request, f"Student {full_name} (LRN: {lrn}) removed from roster.")
        return redirect('/dashboard/#section-roster')

    return redirect('/dashboard/#section-roster')


def check_student_lrn_ajax(request):
    raw_lrn = request.GET.get('lrn') or request.POST.get('lrn') or ''
    lrn = re.sub(r'\D', '', raw_lrn)

    if not lrn:
        return JsonResponse({'found': False, 'message': 'No LRN provided.'})

    if len(lrn) != 12:
        return JsonResponse({'found': False, 'message': 'LRN must be exactly 12 numeric digits.'})

    student = ValidStudent.objects.filter(lrn_number=lrn).first()
    if not student:
        return JsonResponse({
            'found': False,
            'message': 'LRN not found in official student roster. Please verify your LRN or contact the admin.'
        })

    # Always return student credentials from the roster so they are automatically filled up in the registration form
    return JsonResponse({
        'found': True,
        'first_name': student.first_name,
        'last_name': student.last_name,
        'middle_name': student.middle_name or '',
        'no_middle_name': not bool(student.middle_name),
        'suffix': student.suffix or '',
        'grade_level': student.grade_level,
        'section': student.section,
        'full_name': student.full_name,
        'message': f"Student record found: {student.full_name} ({student.grade_level} - {student.section})"
    })


@login_required(login_url='login')
@user_passes_test(is_super_admin, login_url='home')
def promote_students(request):
    """
    Handles automatic grade advancement and year-end promotion:
    - Grade 1 -> Grade 2, Grade 2 -> Grade 3, ..., Grade 5 -> Grade 6
    - Grade 6 -> Graduated / Archived (moves user to Archive tab)
    - Syncs across UserProfile and ValidStudent roster records
    - Records every promotion in AuditLog
    """
    if request.method != 'POST':
        return redirect('/dashboard/#section-promotion')

    mode = request.POST.get('mode', 'section')

    promoted_users_count = 0
    graduated_users_count = 0
    promoted_roster_count = 0

    if mode == 'section':
        source_grade = (request.POST.get('source_grade') or request.POST.get('grade_level') or '').strip()
        source_section = (request.POST.get('source_section') or request.POST.get('section') or '').strip()
        target_section = request.POST.get('target_section', '').strip()

        next_grade = NEXT_GRADE_MAP.get(source_grade)
        if not next_grade:
            messages.error(request, f"Invalid grade level: {source_grade}")
            return redirect('/dashboard/#section-promotion')

        if next_grade != 'Graduated':
            valid_dest_secs = GRADE_SECTIONS.get(next_grade, [])
            if not target_section or target_section.upper() not in [s.upper() for s in valid_dest_secs]:
                target_section = valid_dest_secs[0] if valid_dest_secs else source_section

        # Update UserProfiles
        student_profiles = UserProfile.objects.filter(
            role='CLIENT',
            is_archived=False,
            is_approved=True,
            grade_level=source_grade,
            section__iexact=source_section
        ).select_related('user')

        for prof in student_profiles:
            u = prof.user
            if next_grade == 'Graduated':
                prof.is_archived = True
                prof.save()
                u.is_active = False
                u.save()
                graduated_users_count += 1
                log_audit_event(
                    request, 'graduate', u,
                    metadata={'from_grade': source_grade, 'from_section': source_section, 'status': 'Graduated and Archived'},
                    target_label=f"Graduated {u.username} from {source_grade} {source_section}"
                )
            else:
                prof.grade_level = next_grade
                prof.section = target_section
                prof.save()
                promoted_users_count += 1
                log_audit_event(
                    request, 'promote', u,
                    metadata={'from_grade': source_grade, 'to_grade': next_grade, 'from_section': source_section, 'to_section': target_section},
                    target_label=f"Promoted {u.username} from {source_grade} {source_section} to {next_grade} {target_section}"
                )

        # Sync matching ValidStudent roster records for this section
        roster_qs = ValidStudent.objects.filter(
            grade_level=source_grade,
            section__iexact=source_section
        )
        for s in roster_qs:
            if next_grade != 'Graduated':
                s.grade_level = next_grade
                s.section = target_section
                s.save()
                promoted_roster_count += 1

        if next_grade == 'Graduated':
            messages.success(request, f"Successfully graduated and archived {graduated_users_count} Grade 6 students from Section {source_section}.")
        else:
            messages.success(request, f"Successfully promoted {promoted_users_count + promoted_roster_count} student(s) from {source_grade} • Section {source_section} to {next_grade} • Section {target_section}.")

    elif mode == 'batch_sections':
        section_keys = request.POST.getlist('section_keys')
        if not section_keys:
            messages.error(request, "No sections were selected for promotion.")
            return redirect('/dashboard/#section-promotion')

        total_sections = 0
        for sk in section_keys:
            parts = sk.split('::')
            if len(parts) != 2:
                continue
            s_grade, s_sec = parts[0].strip(), parts[1].strip()
            next_grade = NEXT_GRADE_MAP.get(s_grade)
            if not next_grade:
                continue

            valid_dest_secs = GRADE_SECTIONS.get(next_grade, [])
            param_key = f"target_section_{s_grade.replace(' ', '_')}_{s_sec}"
            custom_target_sec = request.POST.get(param_key, '').strip()
            dest_sec = custom_target_sec if (custom_target_sec and custom_target_sec in valid_dest_secs) else (valid_dest_secs[0] if valid_dest_secs else s_sec)

            profiles = UserProfile.objects.filter(
                role='CLIENT',
                is_archived=False,
                is_approved=True,
                grade_level=s_grade,
                section__iexact=s_sec
            ).select_related('user')

            for prof in profiles:
                u = prof.user
                if next_grade == 'Graduated':
                    prof.is_archived = True
                    prof.save()
                    u.is_active = False
                    u.save()
                    graduated_users_count += 1
                    log_audit_event(
                        request, 'graduate', u,
                        metadata={'from_grade': s_grade, 'from_section': s_sec, 'status': 'Graduated and Archived'},
                        target_label=f"Graduated {u.username} from {s_grade} {s_sec}"
                    )
                else:
                    prof.grade_level = next_grade
                    prof.section = dest_sec
                    prof.save()
                    promoted_users_count += 1
                    log_audit_event(
                        request, 'promote', u,
                        metadata={'from_grade': s_grade, 'to_grade': next_grade, 'from_section': s_sec, 'to_section': dest_sec},
                        target_label=f"Promoted {u.username} from {s_grade} {s_sec} to {next_grade} {dest_sec}"
                    )

            if next_grade != 'Graduated':
                ValidStudent.objects.filter(
                    grade_level=s_grade,
                    section__iexact=s_sec
                ).update(grade_level=next_grade, section=dest_sec)

            total_sections += 1

        msg = f"Batch promotion complete across {total_sections} section(s). {promoted_users_count} student(s) promoted"
        if graduated_users_count > 0:
            msg += f", and {graduated_users_count} Grade 6 student(s) graduated and moved to archive"
        msg += "."
        messages.success(request, msg)

    elif mode == 'individual':
        user_ids = [uid.strip() for uid in request.POST.getlist('user_ids') if uid.strip()]
        roster_ids = [rid.strip() for rid in request.POST.getlist('roster_ids') if rid.strip()]
        custom_dest_sec = request.POST.get('target_section', '').strip()

        if not user_ids and not roster_ids:
            messages.error(request, "No individual students were selected.")
            return redirect('/dashboard/#section-promotion')

        if user_ids:
            users = User.objects.filter(id__in=user_ids).select_related('profile')
            for u in users:
                prof = u.profile
                cur_g = prof.grade_level
                next_g = NEXT_GRADE_MAP.get(cur_g)
                if not next_g:
                    continue
                valid_dest_secs = GRADE_SECTIONS.get(next_g, [])
                dest_sec = custom_dest_sec if (custom_dest_sec and custom_dest_sec in valid_dest_secs) else (valid_dest_secs[0] if valid_dest_secs else prof.section)

                if next_g == 'Graduated':
                    prof.is_archived = True
                    prof.save()
                    u.is_active = False
                    u.save()
                    graduated_users_count += 1
                    log_audit_event(
                        request, 'graduate', u,
                        metadata={'from_grade': cur_g, 'from_section': prof.section, 'status': 'Graduated and Archived'},
                        target_label=f"Graduated {u.username} from {cur_g} {prof.section}"
                    )
                else:
                    prof.grade_level = next_g
                    prof.section = dest_sec
                    prof.save()
                    promoted_users_count += 1
                    log_audit_event(
                        request, 'promote', u,
                        metadata={'from_grade': cur_g, 'to_grade': next_g, 'from_section': prof.section, 'to_section': dest_sec},
                        target_label=f"Promoted {u.username} from {cur_g} to {next_g} {dest_sec}"
                    )

                if prof.lrn_number and next_g != 'Graduated':
                    ValidStudent.objects.filter(lrn_number=prof.lrn_number).update(
                        grade_level=next_g,
                        section=dest_sec
                    )

        if roster_ids:
            roster_students = ValidStudent.objects.filter(id__in=roster_ids)
            for s in roster_students:
                cur_g = s.grade_level
                next_g = NEXT_GRADE_MAP.get(cur_g)
                if not next_g or next_g == 'Graduated':
                    continue
                valid_dest_secs = GRADE_SECTIONS.get(next_g, [])
                dest_sec = custom_dest_sec if (custom_dest_sec and custom_dest_sec in valid_dest_secs) else (valid_dest_secs[0] if valid_dest_secs else s.section)
                s.grade_level = next_g
                s.section = dest_sec
                s.save()
                promoted_roster_count += 1

        msg = f"Individual promotion complete: {promoted_users_count + promoted_roster_count} student(s) promoted"
        if graduated_users_count > 0:
            msg += f", and {graduated_users_count} Grade 6 student(s) graduated and moved to archive"
        msg += "."
        messages.success(request, msg)

    return redirect('/dashboard/#section-promotion')


# ====================================================
# TEACHER MINI ACTIVITIES & STUDENT SUBMISSIONS
# ====================================================

def _parse_mini_activity_post(request):
    from datetime import datetime
    title = request.POST.get('title', '').strip()
    instructions = request.POST.get('instructions', '').strip()
    grade_level = request.POST.get('grade_level', '').strip()
    section = request.POST.get('section', '').strip().upper()
    due_date_str = request.POST.get('due_date', '').strip()
    due_time_str = request.POST.get('due_time', '').strip()

    if not title or not grade_level or not section or not due_date_str or not due_time_str:
        return None, "Please fill in the title, grade level, section, submission date, and time."

    if grade_level not in GRADE_SECTIONS or section not in [s.upper() for s in GRADE_SECTIONS[grade_level]]:
        return None, f"Invalid Grade Level ({grade_level}) or Section ({section})."

    try:
        due_date = datetime.strptime(due_date_str, '%Y-%m-%d').date()
        due_time = datetime.strptime(due_time_str, '%H:%M').time()
    except ValueError:
        return None, "Invalid date or time format."

    return {
        'title': title,
        'instructions': instructions,
        'grade_level': grade_level,
        'section': section,
        'due_date': due_date,
        'due_time': due_time,
    }, None


@login_required(login_url='login')
@user_passes_test(is_staff_or_teacher, login_url='home')
def mini_activity_create(request):
    if request.method != 'POST':
        return redirect('/dashboard/#section-mini-activities')

    data, err = _parse_mini_activity_post(request)
    if err:
        messages.error(request, err)
        return redirect('/dashboard/#section-mini-activities')

    act = MiniActivity.objects.create(
        teacher=request.user,
        title=data['title'],
        instructions=data['instructions'],
        grade_level=data['grade_level'],
        section=data['section'],
        due_date=data['due_date'],
        due_time=data['due_time'],
        activity_file=request.FILES.get('activity_file'),
    )
    log_audit_event(
        request, 'create', act,
        {'grade': act.grade_level, 'section': act.section},
        target_label=f"Mini Activity: {act.title}"
    )
    messages.success(request, f"Mini Activity '{act.title}' posted for {act.grade_level} • Section {act.section}!")
    return redirect('/dashboard/#section-mini-activities')


@login_required(login_url='login')
@user_passes_test(is_staff_or_teacher, login_url='home')
def mini_activity_edit(request, pk):
    act = get_object_or_404(MiniActivity, pk=pk)
    if not is_super_admin(request.user) and act.teacher != request.user:
        messages.error(request, "You do not have permission to edit this activity.")
        return redirect('/dashboard/#section-mini-activities')

    if request.method != 'POST':
        return redirect('/dashboard/#section-mini-activities')

    data, err = _parse_mini_activity_post(request)
    if err:
        messages.error(request, err)
        return redirect('/dashboard/#section-mini-activities')

    act.title = data['title']
    act.instructions = data['instructions']
    act.grade_level = data['grade_level']
    act.section = data['section']
    act.due_date = data['due_date']
    act.due_time = data['due_time']
    if request.FILES.get('activity_file'):
        act.activity_file = request.FILES.get('activity_file')
    elif request.POST.get('remove_activity_file') == '1' and act.activity_file:
        act.activity_file.delete(save=False)
        act.activity_file = None
    act.save()

    log_audit_event(
        request, 'update', act,
        {'grade': act.grade_level, 'section': act.section},
        target_label=f"Mini Activity: {act.title}"
    )
    messages.success(request, f"Mini Activity '{act.title}' updated! Students in {act.grade_level} • {act.section} will be notified.")
    return redirect('/dashboard/#section-mini-activities')


@login_required(login_url='login')
@user_passes_test(is_staff_or_teacher, login_url='home')
def mini_activity_archive(request, pk):
    act = get_object_or_404(MiniActivity, pk=pk)
    if not is_super_admin(request.user) and act.teacher != request.user:
        messages.error(request, "You do not have permission to archive this activity.")
        return redirect('/dashboard/#section-mini-activities')

    if request.method == 'POST':
        act.is_archived = True
        act.save()
        log_audit_event(request, 'archive', act, {'source': 'dashboard'}, target_label=act.title)
        messages.success(request, f"Mini Activity '{act.title}' moved to archive.")
        return redirect('/dashboard/#section-mini-activities')

    return render(request, 'main/confirm_delete.html', {'object': act})


@login_required(login_url='login')
@user_passes_test(is_staff_or_teacher, login_url='home')
def mini_activity_restore(request, pk):
    act = get_object_or_404(MiniActivity, pk=pk)
    if not is_super_admin(request.user) and act.teacher != request.user:
        messages.error(request, "You do not have permission to restore this activity.")
        return redirect('/dashboard/#section-archive')

    act.is_archived = False
    act.save()
    log_audit_event(request, 'restore', act, {'source': 'dashboard'}, target_label=act.title)
    messages.success(request, f"Mini Activity '{act.title}' restored.")
    return redirect('/dashboard/#section-archive')


@login_required(login_url='login')
@user_passes_test(is_staff_or_teacher, login_url='home')
def mini_activity_permanent_delete(request, pk):
    act = get_object_or_404(MiniActivity, pk=pk)
    if not is_super_admin(request.user) and act.teacher != request.user:
        messages.error(request, "You do not have permission to delete this activity.")
        return redirect('/dashboard/#section-archive')

    if request.method == 'POST':
        log_audit_event(request, 'delete', act, {'source': 'dashboard'}, target_label=act.title)
        act.delete()
        messages.success(request, "Mini Activity permanently deleted.")
        return redirect('/dashboard/#section-archive')

    return render(request, 'main/confirm_delete.html', {'object': act, 'permanent': True})


def _student_matches_activity(user, activity):
    if not hasattr(user, 'profile'):
        return False
    prof = user.profile
    if prof.role != 'CLIENT':
        return False
    return (
        prof.grade_level == activity.grade_level
        and (prof.section or '').strip().upper() == (activity.section or '').strip().upper()
    )


@login_required(login_url='login')
def student_my_activities(request):
    if not hasattr(request.user, 'profile') or request.user.profile.role != 'CLIENT':
        return redirect('dashboard')

    profile = request.user.profile
    if profile.grade_level and (profile.section or '').strip():
        activities = list(
            MiniActivity.objects.filter(
                is_archived=False,
                grade_level=profile.grade_level,
                section__iexact=profile.section.strip(),
            )
            .select_related('teacher')
            .order_by('-updated_at', '-created_at')
        )
    else:
        activities = []

    all_subs = MiniActivitySubmission.objects.filter(
        student=request.user,
        activity__in=activities
    ).order_by('-attempt_number', '-submitted_at')

    from collections import defaultdict
    subs_by_act = defaultdict(list)
    for sub in all_subs:
        subs_by_act[sub.activity_id].append(sub)

    pending_count = 0
    completed_count = 0
    for act in activities:
        subs = subs_by_act.get(act.id, [])
        act.my_submissions = subs
        act.is_submitted = len(subs) > 0
        act.latest_submission = subs[0] if subs else None
        if act.is_submitted:
            completed_count += 1
        else:
            pending_count += 1

    return render(request, 'main/my_activities.html', {
        'activities': activities,
        'pending_count': pending_count,
        'completed_count': completed_count,
    })


@login_required(login_url='login')
def mini_activity_detail(request, pk):
    act = get_object_or_404(MiniActivity, pk=pk, is_archived=False)
    is_owner_teacher = (act.teacher_id == request.user.id)
    is_admin = is_super_admin(request.user)
    is_target_student = _student_matches_activity(request.user, act)

    if not (is_target_student or is_owner_teacher or is_admin):
        messages.error(request, "You do not have access to this activity.")
        return redirect('home')

    # Record open in Track Records when student opens this activity
    if is_target_student:
        track_rec, created = MiniActivityTrackRecord.objects.get_or_create(
            activity=act,
            student=request.user,
            defaults={'open_count': 1}
        )
        if not created:
            track_rec.open_count += 1
            track_rec.save(update_fields=['open_count', 'last_opened_at'])

    submissions = MiniActivitySubmission.objects.filter(
        activity=act,
        student=request.user
    ).order_by('-attempt_number', '-submitted_at') if is_target_student else []

    return render(request, 'main/activity_detail.html', {
        'activity': act,
        'submissions': submissions,
        'is_target_student': is_target_student,
        'is_owner_teacher': is_owner_teacher or is_admin,
    })


@login_required(login_url='login')
def mini_activity_submit(request, pk):
    act = get_object_or_404(MiniActivity, pk=pk, is_archived=False)
    if not _student_matches_activity(request.user, act):
        messages.error(request, "You do not have permission to submit work for this activity.")
        return redirect('home')

    if request.method == 'POST':
        uploaded_file = request.FILES.get('submitted_file')
        notes = request.POST.get('notes', '').strip()

        if not uploaded_file:
            messages.error(request, "Please attach your work file before submitting.")
            return redirect('mini_activity_detail', pk=act.pk)

        # Preserve all previous submissions by creating a new submission attempt record
        prev_count = MiniActivitySubmission.objects.filter(activity=act, student=request.user).count()
        next_attempt = prev_count + 1

        MiniActivitySubmission.objects.create(
            activity=act,
            student=request.user,
            submitted_file=uploaded_file,
            notes=notes,
            attempt_number=next_attempt,
        )

        # Ensure track record exists when student submits
        track_rec, created = MiniActivityTrackRecord.objects.get_or_create(
            activity=act,
            student=request.user,
            defaults={'open_count': 1}
        )
        if not created:
            track_rec.save(update_fields=['last_opened_at'])

        if next_attempt == 1:
            messages.success(request, f"Your work for '{act.title}' has been submitted!")
        else:
            messages.success(request, f"Resubmission (Attempt #{next_attempt}) uploaded! Your teacher can still view all previous attempts.")

        next_url = request.POST.get('next', '').strip()
        if next_url == 'my_activities':
            return redirect('student_my_activities')
        return redirect('mini_activity_detail', pk=act.pk)

    return redirect('mini_activity_detail', pk=act.pk)

