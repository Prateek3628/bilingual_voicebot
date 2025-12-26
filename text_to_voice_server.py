#!/usr/bin/env python3
"""
Text-to-Voice Socket.IO Server for Frontend Integration
Accepts text queries and streams audio responses to browser
"""

import socketio
import logging
import asyncio
import os
import sys
import time
import base64
import io
from pathlib import Path
from aiohttp import web
from typing import Iterator
from openai import OpenAI

# Load environment variables first
from dotenv import load_dotenv
load_dotenv()

# Add current directory to Python path
sys.path.append(str(Path(__file__).parent))

from chatbot import ChatBot

# Configure logging
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s'
)
logger = logging.getLogger(__name__)

# Create Socket.IO server with CORS enabled
sio = socketio.AsyncServer(
    cors_allowed_origins='*',  # Allow all origins for development
    async_mode='aiohttp',
    logger=True,
    engineio_logger=True
)

app = web.Application()
sio.attach(app)

# Store client sessions
clients = {}

# Track active responses for interruption handling
active_responses = {}  # {sid: {'task': asyncio.Task, 'interrupted': bool}}


class SpeechToTextHandler:
    """Handles speech-to-text conversion using OpenAI Whisper."""
    
    def __init__(self):
        """Initialize STT handler."""
        from config import config
        self.client = OpenAI(api_key=config.openai_api_key)
    
    async def transcribe_audio(self, audio_data: bytes, audio_format: str = "webm") -> str:
        """
        Transcribe audio to text using OpenAI Whisper.
        
        Args:
            audio_data: Audio data as bytes
            audio_format: Audio format (webm, mp3, wav, etc.)
            
        Returns:
            Transcribed text
        """
        try:
            # Create a file-like object from bytes
            audio_file = io.BytesIO(audio_data)
            audio_file.name = f"audio.{audio_format}"
            
            # Run in executor to avoid blocking
            loop = asyncio.get_event_loop()
            transcript = await loop.run_in_executor(
                None,
                lambda: self.client.audio.transcriptions.create(
                    model="whisper-1",
                    file=audio_file
                    # No language specified - Whisper will auto-detect (supports Arabic)
                )
            )
            
            return transcript.text
            
        except Exception as e:
            logger.error(f"Error transcribing audio: {e}")
            raise





class AWSPollyTTSHandler:
    """Handles text-to-speech conversion using AWS Polly."""
    
    def __init__(self):
        """Initialize AWS Polly TTS handler."""
        from config import config
        
        # Validate AWS credentials
        if not config.aws_access_key_id or not config.aws_secret_access_key:
            raise ValueError(
                "AWS credentials are required for Polly TTS. "
                "Please set AWS_ACCESS_KEY_ID and AWS_SECRET_ACCESS_KEY environment variables."
            )
        
        try:
            import boto3
            from contextlib import closing
            
            self.polly = boto3.client(
                'polly',
                region_name=config.aws_region,
                aws_access_key_id=config.aws_access_key_id,
                aws_secret_access_key=config.aws_secret_access_key
            )
            self.voice_id = config.polly_voice_id
            self.output_format = config.polly_output_format
            self.closing = closing
            
            # Available voices organized by gender
            self.available_voices = {
                'male': ['Stephen', 'Joey', 'Justin', 'Matthew', 'Kevin'],
                'female': ['Kendra', 'Kimberly', 'Ruth', 'Joanna', 'Salli', 'Gregory', 'Ivy', 'Danielle']
            }
            
            # Arabic voices (use standard engine, not neural)
            self.arabic_voices = ['Zeina', 'Hala']
            
            # Voices that support Neural Engine
            self.neural_voices = {
                'Joanna', 'Matthew', 'Ivy', 'Kevin', 'Kimberly', 'Salli', 'Joey', 'Justin',
                'Kendra', 'Ruth', 'Stephen', 'Gregory', 'Danielle'
            }
            
            logger.info(f"✅ AWS Polly TTS initialized (region: {config.aws_region}, voice: {self.voice_id})")
            logger.info(f"🌍 Supported languages: English, Arabic")
            
        except ImportError:
            raise ImportError("boto3 is required for AWS Polly TTS. Install it with: pip install boto3")
        except Exception as e:
            logger.error(f"Failed to initialize AWS Polly client: {e}")
            raise
    
    async def text_to_speech_stream(self, text: str, voice_id: str = None) -> Iterator[bytes]:
        """
        Convert text to speech using AWS Polly and return audio stream.
        
        Args:
            text: Text to convert to speech
            voice_id: Optional voice ID to use (overrides default)
            
        Yields:
            Audio chunks as bytes
        """
        start = time.perf_counter()
        
        # Use provided voice_id or fall back to default
        voice_to_use = voice_id or self.voice_id
        
        # Automatically select engine based on voice support
        engine = 'neural' 
        
        # Check if this is an Arabic voice
        is_arabic = voice_to_use in self.arabic_voices
        
        try:
            logger.info(f"🔊 Generating speech with AWS Polly (voice: {voice_to_use}, engine: {engine}, arabic: {is_arabic})")
            
            # Build synthesis parameters
            synthesis_params = {
                'Text': text,
                'OutputFormat': 'mp3',
                'VoiceId': voice_to_use,
                'Engine': engine
            }
            
            # Add LanguageCode for Arabic voices (required for proper Arabic synthesis)
            if is_arabic:
                synthesis_params['LanguageCode'] = 'arb'  # Modern Standard Arabic
                logger.info(f"🌍 Using Arabic language code: arb")
            
            # Make async request to AWS Polly
            loop = asyncio.get_event_loop()
            response = await loop.run_in_executor(
                None,
                lambda: self.polly.synthesize_speech(**synthesis_params)
            )
            
            end = time.perf_counter()
            logger.info(f"Time to get Polly response: {end-start}s")
            
            # Stream audio data in chunks
            with self.closing(response['AudioStream']) as stream:
                chunk_size = 1024  # 1KB chunks
                first = True
                
                while True:
                    # Read chunk from stream
                    chunk = await loop.run_in_executor(None, stream.read, chunk_size)
                    
                    if first and chunk:
                        end = time.perf_counter()
                        logger.info(f"Time to first audio chunk: {end-start}s")
                        first = False
                    
                    if not chunk:
                        break
                    
                    yield chunk
            
            logger.info(f"✅ AWS Polly TTS streaming completed")
            
        except self.polly.exceptions.TextLengthExceededException:
            logger.error("Text is too long for AWS Polly (max 3000 characters)")
            raise Exception("Text is too long for speech synthesis. Please shorten your message.")
        except self.polly.exceptions.InvalidSsmlException:
            logger.error("Invalid SSML in text")
            raise Exception("Invalid text format for speech synthesis.")
        except self.polly.exceptions.ServiceFailureException:
            logger.error("AWS Polly service failure")
            raise Exception("Text-to-speech service is temporarily unavailable. Please try again later.")
        except Exception as e:
            logger.error(f"Error in AWS Polly text_to_speech_stream: {e}")
            raise Exception(f"Text-to-speech error: {str(e)}")
    
    def set_voice(self, voice_id: str) -> bool:
        """
        Change the voice for TTS.
        
        Args:
            voice_id: AWS Polly voice ID
            
        Returns:
            True if voice was changed successfully
        """
        try:
            # Validate voice ID
            all_voices = self.available_voices['male'] + self.available_voices['female'] + self.arabic_voices
            if voice_id not in all_voices:
                logger.warning(f"Invalid voice ID: {voice_id}. Using default voice.")
                return False
            
            self.voice_id = voice_id
            logger.info(f"✅ Voice changed to: {voice_id}")
            return True
        except Exception as e:
            logger.error(f"Error changing voice: {e}")
            return False
    
    def get_available_voices(self) -> dict:
        """
        Get list of available voices.
        
        Returns:
            Dictionary of available voices by gender
        """
        return self.available_voices





# Initialize AWS Polly TTS handler
try:
    logger.info("🔧 Initializing AWS Polly TTS handler...")
    tts_handler = AWSPollyTTSHandler()
    logger.info("✅ AWS Polly TTS handler ready")
        
except ValueError as e:
    logger.error(f"TTS initialization failed: {e}")
    logger.error("Please ensure AWS_ACCESS_KEY_ID and AWS_SECRET_ACCESS_KEY are set in .env file")
    sys.exit(1)
except Exception as e:
    logger.error(f"Unexpected error during TTS initialization: {e}")
    sys.exit(1)


# Initialize STT handler
try:
    stt_handler = SpeechToTextHandler()
except Exception as e:
    logger.error(f"STT initialization failed: {e}")
    sys.exit(1)


# Initialize Azure Translator (optional - for bilingual support)
translator = None
try:
    from translator import AzureTranslator
    from config import config
    
    if config.azure_translator_key:
        logger.info("🔧 Initializing Azure Translator...")
        translator = AzureTranslator(
            subscription_key=config.azure_translator_key,
            region=config.azure_translator_region,
            endpoint=config.azure_translator_endpoint
        )
        logger.info("✅ Azure Translator ready (English/Arabic support enabled)")
    else:
        logger.info("ℹ️  Azure Translator not configured - running in English-only mode")
except Exception as e:
    logger.warning(f"Azure Translator initialization failed: {e}")
    logger.warning("Running in English-only mode")
    translator = None



@sio.event
async def connect(sid, environ, auth=None):
    """Handle client connection."""
    logger.info(f"🔗 Client {sid} connected")
    if auth:
        logger.info(f"📋 Connection data: {auth}")
    
    try:
        # Create individual session for this client
        chatbot = ChatBot()
        session_id, initial_message = chatbot.start_session()  # Get session_id and welcome message
        
        clients[sid] = {
            'chatbot': chatbot,
            'session_id': session_id,
            'voice_id': 'Salli',  # Default English voice
            'language': 'en'  # Default language: English
        }

        
        # Initialize interruption tracking for this client
        active_responses[sid] = {'task': None, 'interrupted': False}
        
        # Send connection status
        await sio.emit('status', {
            'message': 'Connected',
            'type': 'success'
        }, room=sid)
        
        # Send initial greeting asking for name
        await sio.emit('text_response', {
            'response': initial_message,
            'message': initial_message,
            'type': 'initial_greeting',
            'show_chatbox': True
        }, room=sid)
        
        logger.info(f"✅ Session created for client {sid} with initial greeting")
        
        # Generate and stream audio for initial greeting
        await stream_audio_to_client(sid, initial_message)
        
    except Exception as e:
        error_message = str(e)
        logger.error(f"Error creating session for {sid}: {e}")
        
        await sio.emit('error', {
            'message': f'Failed to create session: {error_message}'
        }, room=sid)


@sio.event
async def disconnect(sid):
    """Handle client disconnection."""
    logger.info(f"🔌 Client {sid} disconnected")
    
    if sid in clients:
        client_data = clients[sid]
        chatbot = client_data['chatbot']
        session_id = client_data['session_id']
        try:
            chatbot.end_session(session_id)  # Pass session_id
        except:
            pass
        del clients[sid]
        logger.info(f"🗑️ Session cleaned up for client {sid}")
    
    # Clean up interruption tracking
    if sid in active_responses:
        del active_responses[sid]


@sio.event
async def text_only_query(sid, data):
    """Handle text-only query from client (no audio response)."""
    try:
        if sid not in clients:
            await sio.emit('error_response', {
                'message': 'Session not found'
            }, room=sid)
            return
        
        # Extract query text
        if isinstance(data, dict):
            query_text = data.get('message', '') or data.get('query', '') or data.get('text', '')
        else:
            query_text = str(data)
        
        if not query_text or not query_text.strip():
            await sio.emit('error_response', {
                'message': 'Empty query'
            }, room=sid)
            return
        
        client_data = clients[sid]
        chatbot = client_data['chatbot']
        session_id = client_data['session_id']
        
        logger.info(f"💬 Text-only query from {sid}: '{query_text}'")
        
        # Process query through chatbot
        loop = asyncio.get_event_loop()
        response = await loop.run_in_executor(
            None,
            chatbot.process_message,
            query_text,
            session_id
        )
        
        logger.info(f"✅ Text-only response for {sid}: {response[:50]}...")
        
        # Send ONLY text response (no audio)
        await sio.emit('text_response', {
            'response': response,
            'message': response,
            'original_query': query_text,
            'type': 'text_only'
        }, room=sid)
        
    except Exception as e:
        logger.error(f"Error handling text-only query for {sid}: {e}")
        await sio.emit('error_response', {
            'message': str(e)
        }, room=sid)


@sio.event
async def text_query(sid, data):
    """Handle text query from client."""
    try:
        if sid not in clients:
            await sio.emit('error', {
                'message': 'Session not found'
            }, room=sid)
            return
        
        # INTERRUPTION HANDLING: Cancel previous response if still active
        if sid in active_responses and active_responses[sid]['task']:
            logger.info(f"⚠️ Interrupting previous response for client {sid}")
            active_responses[sid]['interrupted'] = True
            
            # Cancel the previous task
            previous_task = active_responses[sid]['task']
            if previous_task and not previous_task.done():
                previous_task.cancel()
                try:
                    await previous_task
                except asyncio.CancelledError:
                    logger.info(f"✅ Previous response cancelled for {sid}")
            
            # Send interruption signal to client
            await sio.emit('response_interrupted', {
                'message': 'Previous response interrupted'
            }, room=sid)
        
        # Extract query text
        if isinstance(data, dict):
            query_text = data.get('message', '') or data.get('query', '') or data.get('text', '')
        else:
            query_text = str(data)
        
        if not query_text or not query_text.strip():
            await sio.emit('error', {
                'message': 'Empty query'
            }, room=sid)
            return
        
        client_data = clients[sid]
        chatbot = client_data['chatbot']
        session_id = client_data['session_id']  # Get session_id
        
        logger.info(f"💬 Client {sid}: '{query_text}'")
        
        # Send acknowledgment
        await sio.emit('query_received', {
            'message': query_text,
            'status': 'processing'
        }, room=sid)
        
        # Create a new task for this response
        async def process_and_respond():
            try:
                # Reset interruption flag
                active_responses[sid]['interrupted'] = False
                
                # Get user's language preference
                user_language = clients[sid].get('language', 'en')
                original_query = query_text
                
                # If Arabic, translate to English for processing
                if user_language == 'ar' and translator:
                    logger.info(f"🌐 Translating Arabic → English: '{query_text[:50]}...'")
                    loop = asyncio.get_event_loop()
                    query_text_en = await loop.run_in_executor(
                        None,
                        translator.translate_sync,
                        query_text,
                        'ar',
                        'en'
                    )
                    logger.info(f"✅ Translated to: '{query_text_en[:50]}...'")
                else:
                    query_text_en = query_text
                
                # Process query through chatbot (in English)
                logger.info(f"🔄 Processing query for {sid}...")
                
                # Run in executor to avoid blocking
                loop = asyncio.get_event_loop()
                response = await loop.run_in_executor(
                    None,
                    chatbot.process_message,
                    query_text_en,  # Use English query
                    session_id
                )
                
                # Check if interrupted during processing
                if active_responses[sid]['interrupted']:
                    logger.info(f"⚠️ Response interrupted during processing for {sid}")
                    return
                
                logger.info(f"✅ Client {sid} processing completed")
                
                # If Arabic, translate response back to Arabic
                if user_language == 'ar' and translator:
                    logger.info(f"🌐 Translating English → Arabic: '{response[:50]}...'")
                    response_ar = await loop.run_in_executor(
                        None,
                        translator.translate_sync,
                        response,
                        'en',
                        'ar'
                    )
                    logger.info(f"✅ Translated to: '{response_ar[:50]}...'")
                    response = response_ar

                
                # Get contact form state to determine chatbox visibility
                form_state = chatbot.session_manager.get_contact_form_state(session_id)
                
                # Determine if chatbox should be visible
                # Show chatbox when collecting initial user details or contact information
                show_chatbox = form_state in [
                    'initial_collecting_name',
                    'initial_collecting_email',
                    'initial_collecting_phone',
                    'asking_consent',
                    'collecting_name',
                    'collecting_email',
                    'collecting_phone',
                    'collecting_datetime',
                    'collecting_timezone'
                ]
                
                # Determine current field being collected
                current_field = None
                if form_state in ['collecting_name', 'initial_collecting_name']:
                    current_field = 'name'
                elif form_state in ['collecting_email', 'initial_collecting_email']:
                    current_field = 'email'
                elif form_state in ['collecting_phone', 'initial_collecting_phone']:
                    current_field = 'phone'
                elif form_state == 'collecting_datetime':
                    current_field = 'datetime'
                elif form_state == 'collecting_timezone':
                    current_field = 'timezone'
                
                # Send text response with chatbox visibility flag
                await sio.emit('text_response', {
                    'message': response,
                    'original_query': query_text,
                    'type': 'response',
                    'show_chatbox': show_chatbox,  # Flag for frontend
                    'contact_form_state': form_state,  # For debugging
                    'current_field': current_field  # Which field is being collected
                }, room=sid)
                
                logger.info(f"📤 Sent text to client {sid}: {response[:50]}...")
                
                # Check again before audio streaming
                if active_responses[sid]['interrupted']:
                    logger.info(f"⚠️ Response interrupted before audio for {sid}")
                    return
                
                # Generate and stream audio response
                await stream_audio_to_client(sid, response)
                
            except asyncio.CancelledError:
                logger.info(f"⚠️ Response task cancelled for {sid}")
                raise
            except Exception as e:
                logger.error(f"Error processing query for {sid}: {e}")
                await sio.emit('error', {
                    'message': f'Processing error: {str(e)}'
                }, room=sid)
        
        # Start the task and track it
        task = asyncio.create_task(process_and_respond())
        active_responses[sid]['task'] = task
        
        try:
            await task
        except asyncio.CancelledError:
            pass  # Task was cancelled due to interruption
            
    except Exception as e:
        logger.error(f"Error handling query for {sid}: {e}")
        await sio.emit('error', {
            'message': str(e)
        }, room=sid)


@sio.event
async def voice_input(sid, data):
    """Handle voice input from client."""
    try:
        if sid not in clients:
            await sio.emit('error', {
                'message': 'Session not found'
            }, room=sid)
            return
        
        # Extract audio data
        if isinstance(data, dict):
            audio_b64 = data.get('audio', '')
            audio_format = data.get('format', 'webm')
        else:
            logger.error(f"Invalid voice input data format from {sid}")
            await sio.emit('error', {
                'message': 'Invalid audio data format'
            }, room=sid)
            return
        
        if not audio_b64:
            await sio.emit('error', {
                'message': 'Empty audio data'
            }, room=sid)
            return
        
        logger.info(f"🎤 Client {sid} sent voice input ({len(audio_b64)} bytes base64)")
        
        try:
            # Decode base64 audio
            audio_bytes = base64.b64decode(audio_b64)
            
            # Validate audio size
            if len(audio_bytes) < 1000:  # Less than 1KB
                logger.warning(f"Audio too short from {sid}: {len(audio_bytes)} bytes")
                await sio.emit('error', {
                    'message': 'Audio recording too short. Please hold the button longer.'
                }, room=sid)
                return
            
            # Send transcription status
            await sio.emit('transcription_start', {
                'message': 'Transcribing audio...'
            }, room=sid)
            
            # Transcribe audio to text
            transcribed_text = await stt_handler.transcribe_audio(audio_bytes, audio_format)
            
            logger.info(f"📝 Transcribed for {sid}: '{transcribed_text}'")
            
            # Send transcription result
            await sio.emit('transcription_complete', {
                'text': transcribed_text
            }, room=sid)
            
            # Process as text query (reuse existing logic)
            # Create a dict with the transcribed text
            text_data = {'text': transcribed_text}
            await text_query(sid, text_data)
            
        except Exception as e:
            error_msg = str(e)
            logger.error(f"Error processing voice input for {sid}: {e}")
            
            # Check for specific Whisper API errors
            if 'could not be decoded' in error_msg or 'format is not supported' in error_msg:
                await sio.emit('error', {
                    'message': 'Audio format error. Please try again.'
                }, room=sid)
            else:
                await sio.emit('error', {
                    'message': f'Voice processing error: {str(e)}'
                }, room=sid)
            
    except Exception as e:
        logger.error(f"Error handling voice input for {sid}: {e}")
        await sio.emit('error', {
            'message': str(e)
        }, room=sid)


@sio.event
async def change_voice(sid, data):
    """Handle voice change request from client."""
    try:
        if sid not in clients:
            await sio.emit('error', {
                'message': 'Session not found'
            }, room=sid)
            return
        
        # Extract voice ID
        if isinstance(data, dict):
            voice_id = data.get('voice_id', '') or data.get('voiceId', '')
        else:
            voice_id = str(data)
        
        if not voice_id:
            await sio.emit('error', {
                'message': 'No voice ID provided'
            }, room=sid)
            return
        
        logger.info(f"🎙️ Client {sid} requesting voice change to: {voice_id}")
        
        # Change the voice
        success = tts_handler.set_voice(voice_id)
        
        if success:
            await sio.emit('voice_changed', {
                'voice_id': voice_id,
                'message': f'Voice changed to {voice_id}'
            }, room=sid)
            logger.info(f"✅ Voice changed to {voice_id} for client {sid}")
        else:
            await sio.emit('error', {
                'message': f'Invalid voice ID: {voice_id}'
            }, room=sid)
            
    except Exception as e:
        logger.error(f"Error changing voice for {sid}: {e}")
        await sio.emit('error', {
            'message': str(e)
        }, room=sid)


@sio.event
async def get_voices(sid):
    """Send available voices to client."""
    try:
        voices = tts_handler.get_available_voices()
        await sio.emit('available_voices', {
            'voices': voices
        }, room=sid)
        logger.info(f"📋 Sent available voices to client {sid}")
    except Exception as e:
        logger.error(f"Error sending voices to {sid}: {e}")
        await sio.emit('error', {
            'message': str(e)
        }, room=sid)


@sio.event
async def change_language(sid, data):
    """Handle language change request from client."""
    try:
        if sid not in clients:
            await sio.emit('error', {
                'message': 'Session not found'
            }, room=sid)
            return
        
        # Extract language code
        if isinstance(data, dict):
            language = data.get('language', 'en')
        else:
            language = str(data)
        
        # Validate language code
        if language not in ['en', 'ar']:
            await sio.emit('error', {
                'message': f'Unsupported language: {language}. Supported: en, ar'
            }, room=sid)
            return
        
        # Check if translator is available for Arabic
        if language == 'ar' and not translator:
            await sio.emit('error', {
                'message': 'Arabic translation not available. Please configure Azure Translator.'
            }, room=sid)
            return
        
        logger.info(f"🌐 Client {sid} changing language to: {language}")
        
        # Update language preference
        clients[sid]['language'] = language
        
        # Automatically change voice based on language
        if language == 'ar':
            # Switch to Arabic voice (use Hala which supports neural)
            clients[sid]['voice_id'] = 'Hala'
            logger.info(f"🎙️ Auto-switched to Arabic voice: Hala")
        else:
            # Switch to English voice
            clients[sid]['voice_id'] = 'Salli'
            logger.info(f"🎙️ Auto-switched to English voice: Salli")
        
        # Send confirmation
        await sio.emit('language_changed', {
            'language': language,
            'voice_id': clients[sid]['voice_id'],
            'message': f'Language changed to {language}'
        }, room=sid)
        
        logger.info(f"✅ Language changed to {language} for client {sid}")
        
    except Exception as e:
        logger.error(f"Error changing language for {sid}: {e}")
        await sio.emit('error', {
            'message': str(e)
        }, room=sid)




async def stream_audio_to_client(sid: str, text: str):
    """
    Generate audio from text and stream it to the client.
    Supports interruption - stops streaming if client sends new query.
    
    Args:
        sid: Client session ID
        text: Text to convert to audio
    """
    try:
        # Get client's voice preference
        voice_id = clients[sid].get('voice_id', 'Salli')
        
        logger.info(f"🔊 Generating audio for client {sid} (voice: {voice_id})")
        
        # Signal start of audio stream
        await sio.emit('audio_start', {
            'message': 'Starting audio stream...',
            'text_length': len(text)
        }, room=sid)
        
        # Generate and stream audio chunks with client's voice
        chunk_count = 0
        async for audio_chunk in tts_handler.text_to_speech_stream(text, voice_id):

            # Check for interruption before sending each chunk
            if sid in active_responses and active_responses[sid]['interrupted']:
                logger.info(f"⚠️ Audio streaming interrupted for client {sid} at chunk {chunk_count}")
                await sio.emit('audio_interrupted', {
                    'message': 'Audio playback interrupted',
                    'chunks_sent': chunk_count
                }, room=sid)
                return
            
            if audio_chunk:
                # Encode audio chunk as base64 for transmission
                audio_b64 = base64.b64encode(audio_chunk).decode('utf-8')
                
                await sio.emit('audio_chunk', {
                    'data': audio_b64,
                    'chunk_id': chunk_count,
                    'format': 'mp3'  # MP3 format
                }, room=sid)
                
                chunk_count += 1
        
        # Only send completion if not interrupted
        if sid in active_responses and not active_responses[sid]['interrupted']:
            # Signal end of audio stream
            await sio.emit('audio_end', {
                'message': 'Audio stream completed',
                'total_chunks': chunk_count
            }, room=sid)
            
            logger.info(f"🎵 Audio streaming completed for client {sid} ({chunk_count} chunks)")
        
    except asyncio.CancelledError:
        logger.info(f"⚠️ Audio streaming cancelled for client {sid}")
        await sio.emit('audio_interrupted', {
            'message': 'Audio playback cancelled'
        }, room=sid)
        raise
    except Exception as e:
        logger.error(f"Error streaming audio to client {sid}: {e}")
        await sio.emit('error', {
            'message': f'Audio streaming error: {str(e)}'
        }, room=sid)


# Health check endpoint
async def health(request):
    """Health check endpoint."""
    return web.Response(text='Text-to-Voice Socket.IO Server Running')

# Serve the HTML frontend
async def serve_frontend(request):
    """Serve the HTML frontend."""
    try:
        html_path = Path(__file__).parent / 'static' / 'text_to_voice.html'
        with open(html_path, 'r', encoding='utf-8') as f:
            html_content = f.read()
        return web.Response(text=html_content, content_type='text/html')
    except FileNotFoundError:
        return web.Response(text='Frontend HTML file not found', status=404)

# Serve the voice-to-voice interface
async def serve_voice_interface(request):
    """Serve the voice-to-voice HTML frontend."""
    try:
        html_path = Path(__file__).parent / 'static' / 'voice_to_voice.html'
        with open(html_path, 'r', encoding='utf-8') as f:
            html_content = f.read()
        return web.Response(text=html_content, content_type='text/html')
    except FileNotFoundError:
        return web.Response(text='Voice interface HTML file not found', status=404)

# Add routes
app.router.add_get('/', serve_voice_interface)  # Default to voice interface
app.router.add_get('/voice', serve_voice_interface)
app.router.add_get('/text', serve_frontend)  # Text interface for testing
app.router.add_get('/health', health)


def check_environment():
    """Check if all required environment variables are set."""
    issues = []
    
    # Check OpenAI API key
    from config import config
    if not config.openai_api_key:
        issues.append("OpenAI API key is not set. Please set OPENAI_API_KEY environment variable.")
    

    
    # Check if data file exists
    if not os.path.exists(config.data_file_path):
        issues.append(f"Data file not found: {config.data_file_path}")
    
    return issues


def main(host='51.38.38.66', port=8443):
    """Start the Text-to-Voice Socket.IO server."""
    logger.info(f"🚀 Starting Text-to-Voice Socket.IO Server on {host}:{port}")
    logger.info("💬 Each client gets their own session")
    logger.info("🔊 Audio streams in real-time to browser")
    logger.info("🌐 CORS enabled for frontend integration")
    logger.info("-" * 50)
    
    web.run_app(app, host=host, port=port)


if __name__ == '__main__':
    try:
        # Check environment
        issues = check_environment()
        if issues:
            print("❌ Environment check failed:")
            for issue in issues:
                print(f"   • {issue}")
            sys.exit(1)
        
        # Start the Socket.IO server
        main(host='0.0.0.0', port=5000)
        
    except KeyboardInterrupt:
        print("\n👋 Server shutting down...")
    except Exception as e:
        logger.error(f"Failed to start server: {e}")
        print(f"❌ Failed to start server: {e}")
        sys.exit(1)