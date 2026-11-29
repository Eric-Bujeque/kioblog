from django.core.paginator import Paginator
from django.db.models import Q
from django.http import Http404
from django.utils.decorators import method_decorator
from django.views import generic

from kioblog import decorators, models


class HomeView(generic.TemplateView):
    template_name = "kioblog/home.html"

    def get_context_data(self, **kwargs):
        category_slug = kwargs.get("category", False)
        page = kwargs.get("page", 1)
        posts = models.Post.objects.filter(draft=False)

        category = None
        if category_slug:
            category = models.Category.objects.filter(slug=category_slug).first()
            if category is None:
                # Without this, a mistyped or deleted category slug renders an
                # empty archive page with a 200 instead of a 404 - bad for
                # anyone following a stale link, and it feeds search engines
                # a pile of thin, indexable pages for URLs that don't exist.
                raise Http404(f"No category found matching the slug '{category_slug}'")
            posts = posts.filter(category__slug=category_slug)

        paginator = Paginator(posts, 5)
        data = {
            "posts": paginator.get_page(page),
            "page_range": range(1, paginator.num_pages + 1),
            "recent_posts": models.Post.get_recent_posts(),
            "category": category,
            "featured_post": models.Post.objects.filter(draft=False, is_featured=True).first(),
        }

        return data


class TagView(generic.TemplateView):
    template_name = "kioblog/home.html"

    def get_context_data(self, **kwargs):
        tag_slug = kwargs.get("tag")
        page = kwargs.get("page", 1)
        tag = models.Tag.objects.filter(slug=tag_slug).first()
        if tag is None:
            raise Http404(f"No tag found matching the slug '{tag_slug}'")
        posts = models.Post.objects.filter(draft=False, tags__slug=tag_slug)
        paginator = Paginator(posts, 5)
        return {
            "posts": paginator.get_page(page),
            "page_range": range(1, paginator.num_pages + 1),
            "recent_posts": models.Post.get_recent_posts(),
            "tag": tag,
        }


class SearchView(generic.TemplateView):
    template_name = "kioblog/search.html"

    def get_context_data(self, **kwargs):
        query = self.request.GET.get("q", "").strip()
        posts = models.Post.objects.none()
        if query:
            posts = models.Post.objects.filter(draft=False).filter(
                Q(title__icontains=query) | Q(excerpt__icontains=query) | Q(content__icontains=query)
            )
        return {"query": query, "posts": posts, "count": posts.count(), "recent_posts": models.Post.get_recent_posts()}


@method_decorator(decorators.load_recent_posts, name="dispatch")
class PostView(generic.DetailView):
    template_name = "kioblog/post.html"
    model = models.Post

    def get_queryset(self):
        queryset = super().get_queryset()
        user = getattr(self.request, "user", None)
        if not (user and getattr(user, "is_active", False) and getattr(user, "is_staff", False)):
            queryset = queryset.filter(draft=False)
        return queryset

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        post = self.object
        context["prev_post"] = post.get_previous()
        context["next_post"] = post.get_next()
        context["related_posts"] = post.related_posts()
        return context
