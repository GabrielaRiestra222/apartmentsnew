from rest_framework import serializers
from .models import ChatSession


class ChatSessionSerializer(serializers.ModelSerializer):
    class Meta:
        model = ChatSession
        fields = '__all__'
        read_only_fields = ('started_at',)


class ChatMessageInputSerializer(serializers.Serializer):
    session_id = serializers.UUIDField(required=False, allow_null=True)
    message = serializers.CharField(max_length=2000)
    property_id = serializers.IntegerField(required=False, allow_null=True)


class ChatHistoryTurnSerializer(serializers.Serializer):
    role = serializers.ChoiceField(choices=['user', 'assistant'])
    content = serializers.CharField(max_length=4000)


class AdminChatMessageInputSerializer(serializers.Serializer):
    message = serializers.CharField(max_length=2000)
    history = ChatHistoryTurnSerializer(many=True, required=False, default=list, max_length=20)
