from rest_framework.routers import SimpleRouter

from .views import BankAccountViewSet

router = SimpleRouter()
router.register("", BankAccountViewSet, basename="account")

urlpatterns = router.urls
