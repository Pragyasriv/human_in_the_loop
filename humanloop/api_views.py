# humanloop/api_views.py

import difflib
from django.contrib.postgres.search import TrigramSimilarity
from django.db.models.functions import Cast
from django.db.models import TextField
from kb.models import KnowledgeBaseEntry
from request.models import Request, Supervisor
from agent.models import AIResponse
from supervisor.models import SupervisorResponse
from rest_framework.views import APIView
from rest_framework.response import Response
from rest_framework import status

TRIGRAM_THRESHOLD = 0.45   # similarity threshold for trigram match
DIFFLIB_CUTOFF = 0.75       # fallback similarity threshold for difflib


class ChatAPIView(APIView):
    """
    POST /api/chat/
    Body: { "customer_id": 1, "question": "..." }
    """

    def post(self, request):
        customer_id = request.data.get("customer_id")
        question = (request.data.get("question") or "").strip()

        if not question or not customer_id:
            return Response(
                {"detail": "customer_id and question are required"},
                status=status.HTTP_400_BAD_REQUEST
            )

        print(f"🔍 Incoming question from customer {customer_id}: {question}")
        kb_match = None

        # --- 1️⃣ Try TrigramSimilarity (Postgres full-text) ---
        try:
            kb_qs = KnowledgeBaseEntry.objects.annotate(
                qtext=Cast('question', TextField()),
                similarity=TrigramSimilarity('question', question)
            ).order_by('-similarity')

            kb_match = kb_qs.filter(similarity__gt=TRIGRAM_THRESHOLD).first()

            if kb_match:
                print(f"✅ Trigram KB match found: '{kb_match.question[:80]}'")
        except Exception as e:
            print("⚠️ Trigram query error:", repr(e))

        # --- 2️⃣ If trigram matched ---
        if kb_match:
            req = Request.objects.create(customer_id=customer_id, question=question, status='RESOLVED')
            AIResponse.objects.create(request=req, answer_text=kb_match.answer)
            return Response(
                {
                    "answer": kb_match.answer,
                    "source": "ai",
                    "similarity": round(getattr(kb_match, "similarity", 0) or 0, 3),
                    "request_id": req.id
                },
                status=status.HTTP_200_OK
            )

        # --- 3️⃣ Fallback: difflib match ---
        try:
            all_qs = list(KnowledgeBaseEntry.objects.values_list('question', flat=True))
            if all_qs:
                best = difflib.get_close_matches(question, all_qs, n=1, cutoff=DIFFLIB_CUTOFF)
                if best:
                    kb_match = KnowledgeBaseEntry.objects.filter(question=best[0]).first()
                    print(f"✅ difflib KB match: '{kb_match.question[:80]}'")
        except Exception as e:
            print("⚠️ difflib fallback error:", repr(e))

        if kb_match:
            req = Request.objects.create(customer_id=customer_id, question=question, status='RESOLVED')
            #AIResponse.objects.create(request=req, answer_text=kb_match.answer)
            return Response(
                {
                    "answer": kb_match.answer,
                    "source": "ai",
                    "method": "difflib",
                    "request_id": req.id
                },
                status=status.HTTP_200_OK
            )

        # --- 4️⃣ No match: escalate to supervisor ---
        try:
            print("⚠️ No KB match found → Escalating to supervisor.")
            req = Request.objects.create(customer_id=customer_id, question=question, status='PENDING')

            supervisor = Supervisor.objects.first()
            if not supervisor:
                print("⚠️ No supervisor exists in DB!")
                return Response(
                    {"answer": "No supervisor available to handle this request."},
                    status=status.HTTP_500_INTERNAL_SERVER_ERROR
                )

            SupervisorResponse.objects.create(
                request=req,
                supervisor=supervisor,
                answer=""  # empty for now
            )

            return Response(
                {
                    "answer": "Please wait, let me connect with supervisor…",
                    "source": "pending",
                    "request_id": req.id
                },
                status=status.HTTP_202_ACCEPTED
            )


        except Exception as e:
            print("❌ Error while escalating to supervisor:", repr(e))
            return Response(
                {"error": "Failed to escalate question", "details": str(e)},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR
            )


# ============================================================
# 🆕 ChatFollowUpAPIView → check if supervisor answered yet
# ============================================================

class ChatFollowUpAPIView(APIView):
    """
    GET /api/chat/followup/<request_id>/
    Returns the supervisor answer if available.
    """

    def get(self, request, request_id):
        from agent.models import AIResponse
        from request.models import Request

        try:
            req = Request.objects.get(id=request_id)
        except Request.DoesNotExist:
            return Response({"detail": "Invalid request ID"}, status=status.HTTP_404_NOT_FOUND)

        # If supervisor has already resolved the request
        if req.status == "RESOLVED":
            ai_response = AIResponse.objects.filter(request=req).first()
            if ai_response:
                return Response(
                    {"answer": ai_response.answer_text, "source": "supervisor"},
                    status=status.HTTP_200_OK
                )

        # Still pending
        return Response(
            {"answer": "Still waiting for supervisor…", "source": "pending"},
            status=status.HTTP_202_ACCEPTED
        )
