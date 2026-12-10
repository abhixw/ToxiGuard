# flask_server.py - Gas Safety ML API Server (ESP32 Compatible)
from flask import Flask, request, jsonify
from flask_cors import CORS
import joblib
import numpy as np
import os
import traceback
import logging
import socket

# Initialize Flask app
app = Flask(__name__)
CORS(app, origins="*")  # Allow all origins for ESP32 compatibility

# Set up logging
logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s - %(message)s')
logger = logging.getLogger(__name__)

# Global variables
model = None
scaler = None

def get_local_ip():
    """Get the local IP address of this machine"""
    try:
        # Connect to a remote address to get local IP
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        local_ip = s.getsockname()[0]
        s.close()
        return local_ip
    except:
        return "127.0.0.1"

def load_model_files():
    """Load the ML model and scaler from current directory"""
    global model, scaler
    
    try:
        # Load from same directory as this script
        current_dir = os.path.dirname(os.path.abspath(__file__))
        model_path = os.path.join(current_dir, 'simple_gas_safety_model.pkl')
        scaler_path = os.path.join(current_dir, 'simple_scaler.pkl')
        
        # Check if files exist before attempting to load
        if not os.path.exists(model_path):
            logger.error(f"Model file not found: {model_path}")
            return False
        if not os.path.exists(scaler_path):
            logger.error(f"Scaler file not found: {scaler_path}")
            return False
        
        logger.info(f"Loading model from: {model_path}")
        logger.info(f"Loading scaler from: {scaler_path}")
        
        model = joblib.load(model_path)
        scaler = joblib.load(scaler_path)
        
        logger.info("✅ Model and scaler loaded successfully!")
        return True
        
    except FileNotFoundError as e:
        logger.error(f"❌ File not found: {e}")
        logger.error("Make sure 'simple_gas_safety_model.pkl' and 'simple_scaler.pkl' are in the same folder as this script")
        return False
    except Exception as e:
        logger.error(f"❌ Error loading model: {e}")
        logger.error(traceback.format_exc())
        return False

@app.route('/', methods=['GET'])
def home():
    """Home page - API information"""
    local_ip = get_local_ip()
    return jsonify({
        'message': '🚀 Gas Safety ML API Server',
        'status': 'running',
        'server_ip': local_ip,
        'model_loaded': model is not None,
        'scaler_loaded': scaler is not None,
        'endpoints': {
            'predict': '/predict (POST) - Main prediction endpoint',
            'test': '/test (GET) - Test with sample data',
            'health': '/ (GET) - This page',
            'status': '/status (GET) - Server diagnostics'
        },
        'esp32_usage': {
            'prediction_url': f'http://{local_ip}:5000/predict',
            'content_type': 'application/json',
            'method': 'POST',
            'required_fields': ['age', 'co2_ppm', 'co_ppm', 'nh3_ppm', 'nox_ppm', 'alcohol_ppm', 'benzene_ppm', 'smoke_ppm']
        }
    })

@app.route('/predict', methods=['POST', 'OPTIONS'])
def predict_safety():
    """Main prediction endpoint for ESP32 with CORS preflight support"""
    
    # Handle CORS preflight request
    if request.method == 'OPTIONS':
        response = jsonify({'status': 'preflight ok'})
        response.headers.add('Access-Control-Allow-Origin', '*')
        response.headers.add('Access-Control-Allow-Headers', 'Content-Type')
        response.headers.add('Access-Control-Allow-Methods', 'POST')
        return response
    
    try:
        # Check if model is loaded
        if model is None or scaler is None:
            logger.warning("Model not loaded, attempting to load...")
            if not load_model_files():
                error_response = jsonify({'error': 'Failed to load ML model or scaler'})
                error_response.status_code = 500
                return error_response
        
        # Get data from request (handle both JSON and form data)
        if request.is_json:
            data = request.get_json(force=True)
            logger.info("Received JSON data")
        else:
            data = request.form.to_dict()
            logger.info("Received form data")
            
        if not data:
            logger.error("No data received in request")
            error_response = jsonify({'error': 'No data received'})
            error_response.status_code = 400
            return error_response
        
        logger.info(f"📨 Received prediction request: {data}")
        
        # Validate required fields (same order as training)
        required_fields = ['age', 'co2_ppm', 'co_ppm', 'nh3_ppm', 
                          'nox_ppm', 'alcohol_ppm', 'benzene_ppm', 'smoke_ppm']
        
        missing_fields = [field for field in required_fields if field not in data]
        if missing_fields:
            error_msg = f'Missing required fields: {missing_fields}'
            logger.error(error_msg)
            error_response = jsonify({'error': error_msg})
            error_response.status_code = 400
            return error_response
        
        # Convert string values to float (ESP32 might send strings)
        try:
            features = np.array([[
                float(str(data['age']).strip()),
                float(str(data['co2_ppm']).strip()),
                float(str(data['co_ppm']).strip()), 
                float(str(data['nh3_ppm']).strip()),
                float(str(data['nox_ppm']).strip()),
                float(str(data['alcohol_ppm']).strip()),
                float(str(data['benzene_ppm']).strip()),
                float(str(data['smoke_ppm']).strip())
            ]])
        except (ValueError, TypeError) as e:
            error_msg = f'Invalid numeric data: {str(e)}'
            logger.error(error_msg)
            error_response = jsonify({'error': error_msg})
            error_response.status_code = 400
            return error_response
        
        logger.info(f"🔍 Input features: {features[0]}")
        
        # Apply same scaling as training
        features_scaled = scaler.transform(features)
        logger.info(f"⚖️  Scaled features: {features_scaled[0]}")
        
        # Make prediction using trained model
        prediction = model.predict(features_scaled)[0]
        confidence_proba = model.predict_proba(features_scaled)[0]
        
        # Format results
        safety_status = "SAFE" if prediction == 1 else "NOT_SAFE"
        confidence_score = max(confidence_proba) * 100
        safe_probability = confidence_proba[1] * 100
        danger_probability = confidence_proba[0] * 100
        
        # Create detailed response (ESP32 friendly format)
        response_data = {
            'status': safety_status,
            'confidence': round(confidence_score, 1),
            'prediction': int(prediction),
            'probabilities': {
                'safe': round(safe_probability, 1),
                'not_safe': round(danger_probability, 1)
            },
            'success': True,
            'timestamp': str(int(os.times()[0])),  # Simple timestamp
            'input_data': data
        }
        
        logger.info(f"🎯 Prediction: {safety_status} ({confidence_score:.1f}% confidence)")
        logger.info(f"   Safe: {safe_probability:.1f}% | Not Safe: {danger_probability:.1f}%")
        
        # Create response with proper headers
        response = jsonify(response_data)
        response.headers.add('Access-Control-Allow-Origin', '*')
        response.headers.add('Content-Type', 'application/json')
        
        return response
        
    except ValueError as e:
        error_msg = f'Invalid input data: {str(e)}'
        logger.error(f"❌ {error_msg}")
        error_response = jsonify({'error': error_msg, 'success': False})
        error_response.status_code = 400
        return error_response
        
    except Exception as e:
        error_msg = f'Prediction error: {str(e)}'
        logger.error(f"❌ {error_msg}")
        logger.error(traceback.format_exc())
        error_response = jsonify({'error': error_msg, 'success': False})
        error_response.status_code = 500
        return error_response

@app.route('/test', methods=['GET'])
def test_endpoint():
    """Test endpoint with sample clean air data"""
    
    # Sample data representing clean indoor air for a 30-year-old
    sample_data = {
        'age': 30,
        'co2_ppm': 450.0,    # Normal indoor CO2
        'co_ppm': 2.0,       # Safe CO level
        'nh3_ppm': 5.0,      # Low ammonia
        'nox_ppm': 12.0,     # Safe NOx
        'alcohol_ppm': 1.0,  # Minimal alcohol
        'benzene_ppm': 2.0,  # Low benzene
        'smoke_ppm': 25.0    # Clear air
    }
    
    logger.info(f"🧪 Testing with sample data: {sample_data}")
    
    try:
        if model is None or scaler is None:
            if not load_model_files():
                return jsonify({'error': 'Failed to load ML model or scaler', 'test_status': 'failed'}), 500
        
        # Create features for prediction
        features = np.array([[
            float(sample_data['age']),
            float(sample_data['co2_ppm']),
            float(sample_data['co_ppm']), 
            float(sample_data['nh3_ppm']),
            float(sample_data['nox_ppm']),
            float(sample_data['alcohol_ppm']),
            float(sample_data['benzene_ppm']),
            float(sample_data['smoke_ppm'])
        ]])
        
        # Make prediction
        features_scaled = scaler.transform(features)
        prediction = model.predict(features_scaled)[0]
        confidence_proba = model.predict_proba(features_scaled)[0]
        
        safety_status = "SAFE" if prediction == 1 else "NOT_SAFE"
        confidence_score = max(confidence_proba) * 100
        
        response_data = {
            'test_status': 'success',
            'sample_data': sample_data,
            'prediction': {
                'status': safety_status,
                'confidence': round(confidence_score, 1),
                'probabilities': {
                    'safe': round(confidence_proba[1] * 100, 1),
                    'not_safe': round(confidence_proba[0] * 100, 1)
                }
            },
            'server_info': {
                'ip': get_local_ip(),
                'port': 5000
            }
        }
        
        response = jsonify(response_data)
        response.headers.add('Access-Control-Allow-Origin', '*')
        return response
        
    except Exception as e:
        logger.error(f"Test endpoint error: {str(e)}")
        error_response = jsonify({
            'test_status': 'failed',
            'error': str(e),
            'sample_data': sample_data
        })
        error_response.status_code = 500
        return error_response

@app.route('/status', methods=['GET'])
def server_status():
    """Server status and diagnostics"""
    
    current_dir = os.path.dirname(os.path.abspath(__file__))
    local_ip = get_local_ip()
    
    return jsonify({
        'server': 'Gas Safety ML API',
        'status': 'running',
        'server_ip': local_ip,
        'model_loaded': model is not None,
        'scaler_loaded': scaler is not None,
        'current_directory': current_dir,
        'files_in_directory': os.listdir(current_dir),
        'required_files': ['simple_gas_safety_model.pkl', 'simple_scaler.pkl'],
        'esp32_connection_url': f'http://{local_ip}:5000/predict'
    })

# Error handlers
@app.errorhandler(404)
def not_found(error):
    response = jsonify({'error': 'Endpoint not found'})
    response.status_code = 404
    response.headers.add('Access-Control-Allow-Origin', '*')
    return response

@app.errorhandler(500)
def internal_error(error):
    response = jsonify({'error': 'Internal server error'})
    response.status_code = 500
    response.headers.add('Access-Control-Allow-Origin', '*')
    return response

def main():
    """Main function to start the server"""
    
    logger.info("🚀 Starting Gas Safety ML API Server...")
    logger.info("=" * 60)
    
    # Get local IP address
    local_ip = get_local_ip()
    
    # Try to load model files on startup
    if load_model_files():
        logger.info("✅ Model files loaded successfully!")
    else:
        logger.warning("⚠️  Warning: Model files not loaded. Will try to load on first request.")
    
    logger.info(f"\n📡 Server Configuration:")
    logger.info(f"   Local IP: {local_ip}")
    logger.info(f"   Port: 5000")
    logger.info(f"   Local URL: http://{local_ip}:5000")
    logger.info(f"   Prediction endpoint: http://{local_ip}:5000/predict")
    logger.info(f"   Test endpoint: http://{local_ip}:5000/test")
    
    logger.info(f"\n🔗 ESP32 Connection Details:")
    logger.info(f"   URL: http://{local_ip}:5000/predict")
    logger.info(f"   Method: POST")
    logger.info(f"   Content-Type: application/json")
    logger.info(f"   ⚠️  Important: Use {local_ip}, NOT 127.0.0.1 or localhost!")
    
    logger.info("\n" + "=" * 60)
    logger.info("Press Ctrl+C to stop the server")
    logger.info("=" * 60 + "\n")
    
    # Start Flask development server
    try:
        app.run(
            host='0.0.0.0',     # Allow connections from other devices
            port=5000,
            debug=False,        # Disable debug for production stability
            use_reloader=False, # Prevent auto-reload issues
            threaded=True       # Enable threading for multiple ESP32 connections
        )
    except KeyboardInterrupt:
        logger.info("\n🛑 Server stopped by user")
    except Exception as e:
        logger.error(f"❌ Server error: {e}")

if __name__ == '__main__':
    main() 