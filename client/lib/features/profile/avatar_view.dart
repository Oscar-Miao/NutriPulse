import 'dart:convert';
import 'dart:ui' as ui;
import 'package:flutter/material.dart';
import '../../core/api.dart';
import '../../core/data.dart';
import '../../ui/design.dart';

final avatarBase64Pattern = RegExp(
  r'^(?:[A-Za-z0-9+/]{4})*(?:[A-Za-z0-9+/]{2}==|[A-Za-z0-9+/]{3}=)?$',
);

void validateAvatar(dynamic raw) {
  if (raw is! Map<String, dynamic> ||
      raw['has_image'] is! bool ||
      raw['version'] is! String ||
      !RegExp(
        r'^[1-9][0-9]{0,18}:(?:0|[1-9][0-9]{0,18})$',
      ).hasMatch(raw['version'])) {
    throw ApiException('头像响应或版本无效', code: 'INVALID_RESPONSE');
  }
  if (raw['has_image'] == false) {
    if ([
      'image_base64',
      'image_sha256',
      'mime_type',
      'width',
      'height',
    ].any((key) => !raw.containsKey(key) || raw[key] != null)) {
      throw ApiException('空头像响应字段不一致', code: 'INVALID_RESPONSE');
    }
    return;
  }
  if (raw['image_base64'] is! String ||
      raw['image_base64'].length > 800000 ||
      !raw['image_base64'].startsWith('/9j/') ||
      !avatarBase64Pattern.hasMatch(raw['image_base64']) ||
      raw['mime_type'] != 'image/jpeg' ||
      raw['image_sha256'] is! String ||
      !RegExp(r'^[0-9a-f]{64}$').hasMatch(raw['image_sha256']) ||
      [
        'width',
        'height',
      ].any((key) => raw[key] is! int || raw[key] < 1 || raw[key] > 512)) {
    throw ApiException('头像图片内容或尺寸无效', code: 'INVALID_RESPONSE');
  }
}

Future<void> validateAvatarPixels(Json data) async {
  if (data['has_image'] == false) return;
  late int width, height;
  try {
    final codec = await ui.instantiateImageCodec(
      base64Decode(data['image_base64']),
    );
    try {
      final frame = await codec.getNextFrame();
      width = frame.image.width;
      height = frame.image.height;
      frame.image.dispose();
    } finally {
      codec.dispose();
    }
  } on Exception catch (failure) {
    throw ApiException(
      '头像图片无法完整解码，保留原请求供核对',
      code: 'INVALID_RESPONSE',
      cause: failure,
    );
  }
  if (width != data['width'] || height != data['height']) {
    throw ApiException('头像实际尺寸与响应不一致，保留原请求供核对', code: 'INVALID_RESPONSE');
  }
}

class AvatarPicture extends StatelessWidget {
  final Json data;
  final double size;
  const AvatarPicture({super.key, required this.data, this.size = 84});
  @override
  Widget build(BuildContext context) => Semantics(
    label: data['has_image'] == true ? '个人头像' : '尚未设置头像',
    image: true,
    child: data['has_image'] == false
        ? CircleAvatar(
            radius: size / 2,
            backgroundColor: P.green,
            child: Icon(
              Icons.person_rounded,
              color: Colors.white,
              size: size * .45,
            ),
          )
        : ClipOval(
            child: SizedBox.square(
              dimension: size,
              child: Image.memory(
                base64Decode(data['image_base64']),
                fit: BoxFit.cover,
                errorBuilder: (_, _, _) =>
                    const Center(child: Text('头像无法解码，请重新读取')),
              ),
            ),
          ),
  );
}
