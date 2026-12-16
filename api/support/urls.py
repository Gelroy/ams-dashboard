from rest_framework.routers import DefaultRouter

from .views import NoticeViewSet, TicketViewSet

router = DefaultRouter()
router.register(r"support-tickets", TicketViewSet, basename="support-ticket")
router.register(r"notices", NoticeViewSet, basename="notice")

urlpatterns = router.urls
