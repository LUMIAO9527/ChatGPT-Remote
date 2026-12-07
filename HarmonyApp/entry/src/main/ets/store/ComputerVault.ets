import { asset } from '@kit.AssetStoreKit';
import { util } from '@kit.ArkTS';
import { SavedComputer } from '../net/NativeGateway';

export class ComputerVault {
  private static fields(): asset.AssetMap {
    const values: asset.AssetMap = new Map();
    values.set(asset.Tag.ALIAS,new util.TextEncoder().encodeInto('chatgptremote-native-v1'));
    return values;
  }
  static load(): SavedComputer | null {
    try {
      const query = ComputerVault.fields();
      query.set(asset.Tag.RETURN_TYPE,asset.ReturnType.ALL);
      const secret = asset.querySync(query)[0]?.get(asset.Tag.SECRET) as Uint8Array;
      return JSON.parse(util.TextDecoder.create('utf-8').decodeToString(secret)) as SavedComputer;
    } catch (_) { return null; }
  }
  static save(computer: SavedComputer): void {
    const values = ComputerVault.fields();
    values.set(asset.Tag.SECRET,new util.TextEncoder().encodeInto(JSON.stringify(computer)));
    values.set(asset.Tag.ACCESSIBILITY,asset.Accessibility.DEVICE_UNLOCKED);
    values.set(asset.Tag.CONFLICT_RESOLUTION,asset.ConflictResolution.OVERWRITE);
    asset.addSync(values);
  }
  static clear(): void {
    try { asset.removeSync(ComputerVault.fields()); } catch (_) {}
  }
}
